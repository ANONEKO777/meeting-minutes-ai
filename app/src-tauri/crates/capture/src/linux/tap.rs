//! One record stream, as mono sound with the time each part of it was heard.
//!
//! Sound arrives without a time. For each arrival the tap asks the server how far its recording is
//! behind the device and keeps the sound until the answer is there. Counting back from the answer
//! also gives the right times after a pause, when the device was suspended.

use std::{
    ffi::CString,
    time::{Duration, SystemTime},
};

use pulseaudio::protocol::{
    ChannelMap, Command, CreateRecordStreamReply, LatencyParams, Prop, Props, RecordLatency,
    RecordStreamParams, SampleFormat, SampleSpec,
    stream::{BufferAttr, StreamFlags},
};

use super::{connection::Connection, now};
use crate::{
    CaptureError,
    platform::{Packet, Time},
};

/// How much sound the server collects before it sends some. It also sets how far ahead a sink may
/// play what the monitor shows, so it must not be long.
const FRAGMENT: Duration = Duration::from_millis(40);
/// The server's figures jump about by less than this, except when the server itself ran late.
const JITTER: f64 = 0.008;
/// So many answers in a row must agree on a hole or a repeat. The sound is held until then.
const SURE_AFTER: u32 = 3;
/// How much of a difference in the times is taken over at once, and the most of it for a second of
/// sound. The aligner changes its speed by no more than twice that.
const FOLLOW: f64 = 0.05;
const MAX_DRIFT: f64 = 5e-4;

pub(super) enum Recorded<'a> {
    /// A microphone, or the monitor of an output.
    Source { name: &'a str, playback: bool },
    /// One stream of one app, by the server's number.
    Input(u32),
}

pub(super) struct Tap {
    pub channel: u32,
    rate: u32,
    channels: usize,
    gain: f32,
    held: Vec<f32>,
    question: Option<Question>,
    clock: Clock,
}

struct Question {
    sequence: u32,
    asked: Time,
}

impl Tap {
    pub fn open(connection: &mut Connection, recorded: &Recorded) -> Result<Self, CaptureError> {
        let mut properties = Props::new();
        properties.set(Prop::MediaName, c"meeting recording");
        let (source_name, input, playback) = match *recorded {
            Recorded::Source { name, playback } => (CString::new(name).ok(), None, playback),
            Recorded::Input(input) => (None, Some(input), true),
        };
        let wanted = SampleSpec {
            format: SampleFormat::Float32Le,
            channels: 2,
            sample_rate: 48_000,
        };
        let reply: CreateRecordStreamReply =
            connection.request(&Command::CreateRecordStream(RecordStreamParams {
                sample_spec: wanted,
                channel_map: ChannelMap::stereo(),
                source_name,
                direct_on_input_index: input,
                buffer_attr: BufferAttr {
                    fragment_size: (FRAGMENT.as_secs_f64() * f64::from(wanted.sample_rate)) as u32
                        * 8,
                    ..BufferAttr::default()
                },
                flags: StreamFlags {
                    fix_rate: true,
                    fix_channels: true,
                    // The shared supervisor decides which device follows.
                    no_move: true,
                    adjust_latency: true,
                    ..StreamFlags::default()
                },
                props: properties,
                ..RecordStreamParams::default()
            }))?;
        let channels = usize::from(reply.sample_spec.channels).max(1);
        Ok(Self {
            channel: reply.channel,
            rate: reply.sample_spec.sample_rate,
            channels,
            // A call plays on the front pair of a surround output and leaves the rest silent.
            gain: 1.0 / if playback { channels.min(2) } else { channels } as f32,
            held: Vec::new(),
            question: None,
            clock: Clock::default(),
        })
    }

    pub fn hear(&mut self, bytes: &[u8], connection: &mut Connection) -> Result<(), CaptureError> {
        let (samples, _) = bytes.as_chunks::<4>();
        self.held
            .extend(samples.chunks_exact(self.channels).map(|frame| {
                let sum: f32 = frame.iter().map(|sample| f32::from_le_bytes(*sample)).sum();
                sum * self.gain
            }));
        if self.question.is_none() {
            self.question = Some(Question {
                asked: now(),
                sequence: connection.send(&Command::GetRecordLatency(LatencyParams {
                    channel: self.channel,
                    now: SystemTime::now(),
                }))?,
            });
        }
        Ok(())
    }

    pub fn waits_for(&self, sequence: u32) -> bool {
        self.question
            .as_ref()
            .is_some_and(|question| question.sequence == sequence)
    }

    /// Everything held, with its time. The server sends sound and answers in one row, so all it
    /// had sent when it answered is held here.
    pub fn timed(&mut self, latency: &RecordLatency, answered: Time) -> Option<Packet> {
        let question = self.question.take()?;
        let samples = std::mem::take(&mut self.held);
        if samples.is_empty() {
            return None;
        }
        let frame = 4 * self.channels as i64;
        let queued = (latency.write_offset - latency.read_offset).max(0) / frame;
        let seconds = |samples: f64| samples / f64::from(self.rate);
        let asked = answered.seconds_since(question.asked) / 2.0;
        // A monitor shows sound before it is played, by the latency of its sink.
        let behind = asked + seconds(queued as f64) + latency.source_usec as f64 * 1e-6
            - latency.sink_usec as f64 * 1e-6;
        let length = seconds(samples.len() as f64);
        let measured = later(answered, -behind - length);
        let Some(time) = self.clock.settle(measured, length) else {
            self.held = samples;
            return None;
        };
        Some(Packet {
            time,
            rate: self.rate,
            samples,
        })
    }
}

/// Turns measured times into times that run on evenly and jump only where the sound does.
#[derive(Default)]
struct Clock {
    /// When the next sample is due, if nothing pauses.
    next: Option<Time>,
    /// How many answers in a row did not fit `next`.
    doubts: u32,
}

impl Clock {
    /// The time of the next `length` seconds, or `None` to ask again with more sound.
    fn settle(&mut self, measured: Time, length: f64) -> Option<Time> {
        let time = match self.next.map(|next| (next, measured.seconds_since(next))) {
            Some((next, error)) if error.abs() < JITTER => {
                let most = MAX_DRIFT * length;
                later(next, (error * FOLLOW).clamp(-most, most))
            }
            Some(_) if self.doubts + 1 < SURE_AFTER => {
                self.doubts += 1;
                return None;
            }
            _ => measured,
        };
        self.doubts = 0;
        self.next = Some(later(time, length));
        Some(time)
    }
}

fn later(time: Time, seconds: f64) -> Time {
    Time(time.0 + (seconds * 1e9) as i64)
}

#[cfg(test)]
mod tests {
    use super::*;

    const LENGTH: f64 = 0.040;

    /// Runs the clock over sound that arrives every 40 ms with these errors in its times, in
    /// seconds. Returns the error of each packet that comes out, and how long it is.
    fn errors(measured: impl IntoIterator<Item = f64>) -> Vec<(f64, f64)> {
        let mut clock = Clock::default();
        let (mut start, mut held) = (0.0, 0.0);
        let mut settled = Vec::new();
        for error in measured {
            held += LENGTH;
            if let Some(time) = clock.settle(later(Time(0), start + error), held) {
                settled.push((time.seconds_since(later(Time(0), start)), held));
                start += held;
                held = 0.0;
            }
        }
        settled
    }

    #[test]
    fn rough_times_come_out_even() {
        let settled = errors((0..500).map(|n| if n % 2 == 0 { 0.0 } else { 0.003 }));
        assert_eq!(settled.len(), 500);
        for pair in settled.windows(2) {
            assert!((pair[1].0 - pair[0].0).abs() < 1e-4);
        }
    }

    #[test]
    fn one_late_answer_moves_nothing() {
        let settled = errors((0..50).map(|n| if n == 20 { 0.030 } else { 0.0 }));
        assert!(settled.iter().all(|(error, _)| error.abs() < 1e-4));
        assert_eq!(settled.len(), 49);
    }

    #[test]
    fn a_pause_moves_the_sound_after_it() {
        let settled = errors((0..50).map(|n| if n < 20 { 0.0 } else { 1.5 }));
        assert!(settled[..20].iter().all(|(error, _)| error.abs() < 1e-4));
        assert!(
            settled[20..]
                .iter()
                .all(|(error, _)| (error - 1.5).abs() < 1e-4)
        );
        assert!((settled[20].1 - 3.0 * LENGTH).abs() < 1e-9);
    }
}
