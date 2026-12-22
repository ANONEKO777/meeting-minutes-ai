//! A windowed-sinc low-pass filter that reads a signal at any fractional position.

use std::f64::consts::PI;

use crate::SAMPLE_RATE;

/// Everything above half the output rate must be gone, or it folds back into speech.
const TRANSITION_HZ: f64 = 1000.0;
const STOPBAND_DB: f64 = 80.0;
/// Rows of precomputed weights between two source samples. Interpolating between rows leaves an
/// error near -110 dB.
const PHASES: usize = 256;
const LANES: usize = 8;

pub(crate) struct Kernel {
    rate: u32,
    half: usize,
    weights: Vec<f32>,
}

impl Kernel {
    pub fn new(rate: u32) -> Self {
        let source_rate = f64::from(rate);
        let stop = source_rate.min(f64::from(SAMPLE_RATE)) / 2.0;
        let cutoff = (stop - TRANSITION_HZ / 2.0) / source_rate;
        let length = (STOPBAND_DB - 8.0) / (2.285 * 2.0 * PI * TRANSITION_HZ / source_rate);
        let half = (length / 2.0).ceil() as usize;
        let beta = 0.1102 * (STOPBAND_DB - 8.7);
        let taps = 2 * half;

        let mut weights = Vec::with_capacity((PHASES + 1) * taps);
        for phase in 0..=PHASES {
            let row: Vec<f64> = (0..taps)
                .map(|tap| {
                    let distance = tap as f64 - (half - 1) as f64 - phase as f64 / PHASES as f64;
                    let edge = (distance / half as f64).clamp(-1.0, 1.0);
                    sinc(2.0 * cutoff * distance) * bessel_i0(beta * (1.0 - edge * edge).sqrt())
                })
                .collect();
            let sum: f64 = row.iter().sum();
            weights.extend(row.iter().map(|weight| (weight / sum) as f32));
        }
        Self {
            rate,
            half,
            weights,
        }
    }

    pub fn rate(&self) -> u32 {
        self.rate
    }

    /// How many source samples on each side of a position decide its value.
    pub fn half(&self) -> usize {
        self.half
    }

    /// The filtered signal at `position`, in samples from the start of `source`. Outside `source`
    /// there is silence.
    pub fn read(&self, source: &[f32], position: f64) -> f32 {
        let taps = 2 * self.half;
        let base = position.floor();
        let phase = (position - base) * PHASES as f64;
        let row = phase as usize;
        let blend = (phase - row as f64) as f32;
        let first = base as i64 - (self.half as i64 - 1);
        let near = &self.weights[row * taps..][..taps];
        let far = &self.weights[(row + 1) * taps..][..taps];

        let inside = usize::try_from(first)
            .ok()
            .and_then(|first| source.get(first..first + taps));
        let padded;
        let window = match inside {
            Some(window) => window,
            None => {
                padded = (first..first + taps as i64)
                    .map(|index| {
                        usize::try_from(index)
                            .ok()
                            .and_then(|index| source.get(index))
                            .copied()
                            .unwrap_or(0.0)
                    })
                    .collect::<Vec<f32>>();
                &padded
            }
        };
        dot(window, near) * (1.0 - blend) + dot(window, far) * blend
    }
}

/// Summed in lanes, because the compiler may not reorder one running float sum into SIMD.
fn dot(a: &[f32], b: &[f32]) -> f32 {
    let mut lanes = [0.0f32; LANES];
    let (a_chunks, a_rest) = a.as_chunks::<LANES>();
    let (b_chunks, b_rest) = b.as_chunks::<LANES>();
    let rest: f32 = a_rest.iter().zip(b_rest).map(|(a, b)| a * b).sum();
    for (a, b) in a_chunks.iter().zip(b_chunks) {
        for lane in 0..LANES {
            lanes[lane] += a[lane] * b[lane];
        }
    }
    lanes.iter().sum::<f32>() + rest
}

fn sinc(x: f64) -> f64 {
    if x == 0.0 {
        1.0
    } else {
        (PI * x).sin() / (PI * x)
    }
}

fn bessel_i0(x: f64) -> f64 {
    let mut term = 1.0;
    let mut sum = 1.0;
    for k in 1..=40 {
        term *= (x / (2.0 * f64::from(k))).powi(2);
        sum += term;
    }
    sum
}

#[cfg(test)]
mod tests {
    use super::*;

    fn level_after(rate: u32, frequency: f64) -> f64 {
        let source: Vec<f32> = (0..rate)
            .map(|n| (2.0 * PI * frequency * f64::from(n) / f64::from(rate)).sin() as f32)
            .collect();
        let kernel = Kernel::new(rate);
        let step = f64::from(rate) / f64::from(SAMPLE_RATE);
        let output: Vec<f64> = (2000..14000)
            .map(|n| f64::from(kernel.read(&source, f64::from(n) * step)))
            .collect();
        let power = output.iter().map(|x| x * x).sum::<f64>() / output.len() as f64;
        10.0 * (power * 2.0).log10()
    }

    #[test]
    fn speech_passes_and_anything_that_would_fold_back_is_gone() {
        for rate in [44_100, 48_000, 96_000, 192_000] {
            for kept in [100.0, 1000.0, 3400.0, 7000.0] {
                let level = level_after(rate, kept);
                assert!(level.abs() < 0.05, "{rate} Hz kept {kept} Hz at {level} dB");
            }
            for folded in [8100.0, 9000.0, 15_000.0, 20_000.0] {
                let level = level_after(rate, folded);
                assert!(
                    level < -75.0,
                    "{rate} Hz let {folded} Hz through at {level} dB"
                );
            }
        }
    }

    #[test]
    fn a_headset_at_8_or_16_khz_keeps_its_speech() {
        assert!(level_after(8000, 3000.0).abs() < 0.05);
        assert!(level_after(16_000, 7000.0).abs() < 0.05);
    }
}
