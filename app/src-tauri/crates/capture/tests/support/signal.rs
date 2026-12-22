//! The sound the test player plays and the test expects: a rising tone at -40 dBFS.

use std::f64::consts::TAU;

pub const PART_SECONDS: f64 = 2.0;
pub const PAUSE_SECONDS: f64 = 1.0;
pub const AMPLITUDE: f64 = 0.01;

const LOW_HZ: f64 = 300.0;
const HIGH_HZ: f64 = 3000.0;

/// The sound `seconds` after a part began. Its ends fade, so that no click reaches the speakers.
pub fn at(seconds: f64) -> f64 {
    if !(0.0..PART_SECONDS).contains(&seconds) {
        return 0.0;
    }
    let climb = (HIGH_HZ - LOW_HZ) / PART_SECONDS;
    let fade = (seconds.min(PART_SECONDS - seconds) / 0.02).min(1.0);
    AMPLITUDE * fade * (TAU * (LOW_HZ + climb * seconds / 2.0) * seconds).sin()
}
