//! Stands in on a system that has no capture code yet.

use std::{sync::OnceLock, time::Instant};

use crate::{
    Access, CaptureError, Sources,
    platform::{Feed, Platform, Source, Stream, Time},
};

#[derive(Default)]
pub(crate) struct Current {}

fn now() -> Time {
    static START: OnceLock<Instant> = OnceLock::new();
    Time(START.get_or_init(Instant::now).elapsed().as_nanos() as i64)
}

impl Platform for Current {
    fn clock(&self) -> fn() -> Time {
        now
    }

    fn sources(&self) -> Result<Sources, CaptureError> {
        Ok(Sources {
            microphone_access: Access::Unsupported,
            output_access: Access::Unsupported,
            app_access: Access::Unsupported,
            microphones: Vec::new(),
            outputs: Vec::new(),
            apps: Vec::new(),
        })
    }

    fn open(&self, _source: &Source, _feed: Feed) -> Result<Box<dyn Stream>, CaptureError> {
        Err(CaptureError::Unsupported)
    }
}
