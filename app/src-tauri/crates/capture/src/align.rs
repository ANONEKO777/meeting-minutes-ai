//! Turns timed packets from one device into samples on the session's 16 kHz time line.
//!
//! Sample `n` of the output is what sounded at `origin + n / 16000`. A device's own clock runs a
//! little fast or slow, so the reader follows the packet times by changing its step through the
//! source by at most 0.1 %. That is a smooth change of speed, with no sample added or removed.

use std::collections::VecDeque;

use crate::{
    SAMPLE_RATE,
    platform::{HOLE, Packet, Time, Timing},
    resample::Kernel,
};

/// The same for times taken from a packet's arrival, which depends on when a thread ran.
const GUESSED_JUMP_SECONDS: f64 = 0.100;
/// How fast the reader follows the device's clock, in radians a second. Slow enough to average
/// out the jitter of single packet times, fast enough to stay under a millisecond at 100 ppm.
const FOLLOW: f64 = 0.1;
const MAX_CORRECTION: f64 = 1e-3;
/// Real sound cards stay well inside this.
const MAX_DRIFT: f64 = 5e-4;

pub(crate) struct Aligner {
    origin: Time,
    taken: u64,
    ready: VecDeque<Block>,
    run: Option<Run>,
    kernel: Option<Kernel>,
    /// The device's clock error so far, kept across gaps because it belongs to the device.
    drift: f64,
}

/// Finished samples. Between two blocks there is silence.
struct Block {
    start: u64,
    samples: Vec<f32>,
}

/// Sound without a gap, and how far it has been read.
struct Run {
    source: Vec<f32>,
    /// Where in `source` the output sample `next` lies.
    position: f64,
    next: u64,
    correction: f64,
}

enum Fit {
    Continues { error: f64 },
    Repeats { seconds: f64 },
    Apart,
}

impl Run {
    fn end_seconds(&self, rate: f64) -> f64 {
        self.next as f64 / f64::from(SAMPLE_RATE)
            + (self.source.len() as f64 - self.position) / rate
    }

    fn fit(&self, start: f64, rate: f64, timing: Timing) -> Fit {
        let error = start - self.end_seconds(rate);
        let jump = match timing {
            Timing::Device => HOLE.as_secs_f64(),
            Timing::Guessed => GUESSED_JUMP_SECONDS,
        };
        if error > jump {
            Fit::Apart
        } else if error < -jump {
            Fit::Repeats { seconds: -error }
        } else {
            Fit::Continues { error }
        }
    }
}

impl Aligner {
    pub fn new(origin: Time) -> Self {
        Self {
            origin,
            taken: 0,
            ready: VecDeque::new(),
            run: None,
            kernel: None,
            drift: 0.0,
        }
    }

    /// Places a packet. Returns how many output samples came too late, because `take` had already
    /// passed them. Sound from before the origin and repeated sound is dropped and not counted.
    pub fn push(&mut self, packet: &Packet) -> u64 {
        let rate = f64::from(packet.rate);
        let mut start = packet.time.seconds_since(self.origin);
        let mut samples = &packet.samples[..];

        if self
            .kernel
            .as_ref()
            .is_some_and(|kernel| kernel.rate() != packet.rate)
        {
            self.end_run();
            self.kernel = None;
            self.drift = 0.0;
        }
        match self
            .run
            .as_mut()
            .map(|run| (run.fit(start, rate, packet.timing), run))
        {
            Some((Fit::Continues { error }, run)) => {
                let wanted = 2.0 * FOLLOW * error + self.drift;
                run.correction = wanted.clamp(-MAX_CORRECTION, MAX_CORRECTION);
                if run.correction == wanted {
                    let seconds = samples.len() as f64 / rate;
                    self.drift = (self.drift + FOLLOW * FOLLOW * error * seconds)
                        .clamp(-MAX_DRIFT, MAX_DRIFT);
                }
            }
            Some((Fit::Repeats { seconds }, _)) => {
                let repeated = ((seconds * rate).round() as usize).min(samples.len());
                samples = &samples[repeated..];
                start += repeated as f64 / rate;
            }
            Some((Fit::Apart, _)) => self.end_run(),
            None => {}
        }
        if samples.is_empty() {
            return 0;
        }

        let next = ((start * f64::from(SAMPLE_RATE)).ceil().max(0.0) as u64).max(self.placed());
        let run = self.run.get_or_insert_with(|| Run {
            source: Vec::new(),
            position: (next as f64 / f64::from(SAMPLE_RATE) - start) * rate,
            next,
            correction: self.drift,
        });
        run.source.extend_from_slice(samples);
        self.kernel.get_or_insert_with(|| Kernel::new(packet.rate));
        self.skip_taken();
        self.render(u64::MAX, false);

        let first = (start * f64::from(SAMPLE_RATE)).max(0.0);
        let length = samples.len() as f64 / rate * f64::from(SAMPLE_RATE);
        (self.taken as f64 - first).clamp(0.0, length) as u64
    }

    /// The end of the sound placed so far, as an output sample.
    pub fn placed(&self) -> u64 {
        self.ready
            .back()
            .map_or(self.taken, |block| block.start + block.samples.len() as u64)
    }

    /// The next `count` samples, with silence wherever no sound was placed.
    pub fn take(&mut self, count: usize) -> Vec<f32> {
        let end = self.taken + count as u64;
        if self.placed() < end {
            self.render(end, true);
        }
        let mut output = vec![0.0; count];
        while let Some(block) = self.ready.front_mut().filter(|block| block.start < end) {
            let offset = (block.start - self.taken) as usize;
            let used = block.samples.len().min(count - offset);
            output[offset..offset + used].copy_from_slice(&block.samples[..used]);
            if used == block.samples.len() {
                self.ready.pop_front();
            } else {
                block.samples.drain(..used);
                block.start += used as u64;
            }
        }
        self.taken = end;
        output
    }

    fn end_run(&mut self) {
        self.render(u64::MAX, true);
        self.run = None;
    }

    fn skip_taken(&mut self) {
        if let (Some(run), Some(kernel)) = (&mut self.run, &self.kernel) {
            let behind = self.taken.saturating_sub(run.next);
            run.position += behind as f64 * step(kernel, run);
            run.next += behind;
        }
    }

    /// Reads the run up to `limit`. The last samples need sound that has not arrived; `to_the_end`
    /// reads them anyway, as if silence followed.
    fn render(&mut self, limit: u64, to_the_end: bool) {
        let (Some(run), Some(kernel)) = (&mut self.run, &self.kernel) else {
            return;
        };
        let half = kernel.half() as f64;
        let length = run.source.len() as f64;
        let readable = if to_the_end {
            length + half
        } else {
            length - half
        };
        let step = step(kernel, run);
        let start = run.next;
        let mut samples = Vec::new();
        while run.position < readable && run.next < limit {
            samples.push(kernel.read(&run.source, run.position));
            run.position += step;
            run.next += 1;
        }
        let spent = (run.position - half).max(0.0).min(length) as usize;
        run.source.drain(..spent);
        run.position -= spent as f64;

        if samples.is_empty() {
            return;
        }
        match self.ready.back_mut() {
            Some(block) if block.start + block.samples.len() as u64 == start => {
                block.samples.append(&mut samples);
            }
            _ => self.ready.push_back(Block { start, samples }),
        }
    }
}

fn step(kernel: &Kernel, run: &Run) -> f64 {
    f64::from(kernel.rate()) / f64::from(SAMPLE_RATE) * (1.0 - run.correction)
}

#[cfg(test)]
mod tests {
    use std::f64::consts::TAU;

    use super::*;

    const ORIGIN: Time = Time(5_000_000_000);
    const TONE: f64 = 440.0;

    /// A device that hears a tone whose phase is fixed to true time, through a clock that is off
    /// by `ppm`.
    struct Device {
        rate: u32,
        ppm: f64,
        packet: usize,
        jitter: f64,
    }

    impl Device {
        fn packet(&self, index: u64) -> Packet {
            let true_rate = f64::from(self.rate) * (1.0 + self.ppm * 1e-6);
            let first = index * self.packet as u64;
            let start = first as f64 / true_rate;
            // A fixed scramble in place of a random number.
            let noise = (index.wrapping_mul(0x9E37_79B9_7F4A_7C15) >> 40) as f64 / 2f64.powi(24);
            Packet {
                time: Time(ORIGIN.0 + ((start + (noise - 0.5) * self.jitter) * 1e9) as i64),
                timing: Timing::Device,
                rate: self.rate,
                samples: (0..self.packet)
                    .map(|n| tone((first + n as u64) as f64 / true_rate) as f32)
                    .collect(),
            }
        }
    }

    fn tone(seconds: f64) -> f64 {
        0.5 * (TAU * TONE * seconds).sin()
    }

    /// The time error of a stretch of output against the true tone, in seconds.
    fn time_error(output: &[f32], first: u64) -> f64 {
        let (mut sine, mut cosine) = (0.0, 0.0);
        for (n, sample) in output.iter().enumerate() {
            let phase = TAU * TONE * (first + n as u64) as f64 / f64::from(SAMPLE_RATE);
            sine += f64::from(*sample) * phase.sin();
            cosine += f64::from(*sample) * phase.cos();
        }
        cosine.atan2(sine) / (TAU * TONE)
    }

    /// The largest step in a tone. Neighbours in a sine obey `a + c = 2 cos(w) b`, also while its
    /// speed changes slowly, and a jump of any size breaks that by its own size.
    fn worst_click(output: &[f32]) -> f64 {
        let ratio = 2.0 * (TAU * TONE / f64::from(SAMPLE_RATE)).cos();
        output
            .windows(3)
            .map(|near| {
                (f64::from(near[0]) + f64::from(near[2]) - ratio * f64::from(near[1])).abs()
            })
            .fold(0.0, f64::max)
    }

    fn silent(samples: &[f32]) -> bool {
        samples.iter().all(|sample| *sample == 0.0)
    }

    fn run_with_drift(seconds: u64, device: &Device) {
        let mut aligner = Aligner::new(ORIGIN);
        let mut first = 0;
        let (mut worst_error, mut click) = (0.0f64, 0.0f64);
        let mut heard: Vec<f32> = Vec::new();
        for index in 0.. {
            assert_eq!(aligner.push(&device.packet(index)), 0);
            if aligner.placed() < first + 1600 {
                continue;
            }
            let output = aligner.take(1600);
            if first >= 1600 {
                worst_error = worst_error.max(time_error(&output, first).abs());
                heard.extend_from_slice(&output);
                click = click.max(worst_click(&heard));
                heard.drain(..heard.len() - 2);
            }
            first += 1600;
            if first >= seconds * u64::from(SAMPLE_RATE) {
                break;
            }
        }
        println!(
            "{seconds} s at {} ppm: worst time error {:.3} ms, largest step {click:.6}",
            device.ppm,
            worst_error * 1e3,
        );
        assert!(worst_error < 0.001, "off by {worst_error} s");
        assert!(click < 1e-4, "a click of {click}");
    }

    #[test]
    fn a_clock_that_is_off_is_followed_without_clicks() {
        for ppm in [-100.0, 100.0] {
            run_with_drift(
                60,
                &Device {
                    rate: 48_000,
                    ppm,
                    packet: 480,
                    jitter: 0.001,
                },
            );
        }
    }

    #[test]
    #[ignore = "three hours of sound; run with --release"]
    fn a_clock_that_is_off_is_followed_for_three_hours() {
        run_with_drift(
            3 * 3600,
            &Device {
                rate: 48_000,
                ppm: 100.0,
                packet: 480,
                jitter: 0.001,
            },
        );
    }

    fn exact(rate: u32) -> Device {
        Device {
            rate,
            ppm: 0.0,
            packet: rate as usize / 100,
            jitter: 0.0,
        }
    }

    #[test]
    fn a_gap_is_silence_of_the_same_length() {
        let device = exact(48_000);
        let mut aligner = Aligner::new(ORIGIN);
        for index in (0..100).chain(250..350) {
            aligner.push(&device.packet(index));
        }
        let output = aligner.take(56_000);

        assert!(time_error(&output[100..15_900], 100).abs() < 1e-5);
        assert!(silent(&output[16_050..39_950]));
        assert!(time_error(&output[40_100..55_900], 40_100).abs() < 1e-5);
    }

    #[test]
    fn one_lost_period_is_a_gap_and_not_a_shift() {
        let device = exact(48_000);
        let mut aligner = Aligner::new(ORIGIN);
        for index in (0..100).chain(101..200) {
            aligner.push(&device.packet(index));
        }
        let output = aligner.take(31_900);
        assert!(time_error(&output[100..15_900], 100).abs() < 1e-5);
        assert!(silent(&output[16_050..16_110]));
        assert!(time_error(&output[16_260..], 16_260).abs() < 1e-5);
    }

    #[test]
    fn guessed_times_may_be_rough_without_tearing_the_sound() {
        let device = Device {
            jitter: 0.030,
            ..exact(48_000)
        };
        let mut aligner = Aligner::new(ORIGIN);
        for index in 0..3000 {
            aligner.push(&Packet {
                timing: Timing::Guessed,
                ..device.packet(index)
            });
        }
        let output = aligner.take(479_000);
        assert!(worst_click(&output[2000..]) < 2e-4);
        assert!(time_error(&output[470_000..478_000], 470_000).abs() < 0.005);
    }

    #[test]
    fn a_repeated_packet_is_heard_once() {
        let device = exact(48_000);
        let mut aligner = Aligner::new(ORIGIN);
        for index in 0..200 {
            assert_eq!(aligner.push(&device.packet(index)), 0);
            if index >= 5 && index % 10 == 0 {
                assert_eq!(aligner.push(&device.packet(index - 5)), 0);
            }
        }
        let output = aligner.take(31_000);
        assert!(time_error(&output[100..], 100).abs() < 1e-5);
        assert!(worst_click(&output[100..]) < 1e-4);
    }

    #[test]
    fn a_late_packet_is_counted_and_the_rest_stays_in_place() {
        let device = exact(48_000);
        let mut aligner = Aligner::new(ORIGIN);
        for index in 0..100 {
            aligner.push(&device.packet(index));
        }
        assert!(silent(&aligner.take(24_000)[16_050..]));

        let late: u64 = (100..200)
            .map(|index| aligner.push(&device.packet(index)))
            .sum();
        assert!(late.abs_diff(8000) < 50, "{late}");
        assert!(time_error(&aligner.take(7900)[100..], 24_100).abs() < 1e-4);
    }

    #[test]
    fn a_new_device_format_continues_in_place() {
        let mut aligner = Aligner::new(ORIGIN);
        for index in 0..100 {
            aligner.push(&exact(48_000).packet(index));
        }
        for index in 100..200 {
            aligner.push(&exact(44_100).packet(index));
        }
        let output = aligner.take(31_900);
        assert!(time_error(&output[100..15_900], 100).abs() < 1e-5);
        assert!(time_error(&output[16_100..], 16_100).abs() < 1e-5);
    }

    #[test]
    fn sound_from_before_the_start_is_left_out() {
        let device = exact(48_000);
        let mut aligner = Aligner::new(ORIGIN + std::time::Duration::from_millis(105));
        for index in 0..100 {
            assert_eq!(aligner.push(&device.packet(index)), 0);
        }
        let output = aligner.take(14_000);
        assert!(time_error(&output, 1680).abs() < 1e-5);
    }
}
