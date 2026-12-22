//! Records through the PulseAudio protocol, which both sound servers of a Linux desktop speak:
//! PulseAudio itself and PipeWire with `pipewire-pulse`.
//!
//! The protocol is spoken over the server's socket without `libpulse`. The program therefore
//! starts on a computer that has no sound server, and says so when it is asked to record.
//!
//! `connection` talks to a server, `catalog` is what the server has at one moment, `tap` turns one
//! record stream into timed packets, and `stream` keeps the taps of one track.

mod catalog;
mod connection;
mod stream;
mod tap;

use std::{sync::OnceLock, time::Instant};

use crate::{
    Access, CaptureError, DEFAULT_DEVICE, Device, Sources,
    platform::{Feed, Platform, Source, Stream, Time},
};
use catalog::{Catalog, Endpoints};
use connection::Connection;

#[derive(Default)]
pub(crate) struct Current {}

/// `CLOCK_MONOTONIC`, which stands still while the computer sleeps.
fn now() -> Time {
    static START: OnceLock<Instant> = OnceLock::new();
    Time(START.get_or_init(Instant::now).elapsed().as_nanos() as i64)
}

impl Platform for Current {
    fn clock(&self) -> fn() -> Time {
        now
    }

    /// A desktop asks no permission for sound. A sandbox that refuses it fails the connection.
    fn sources(&self) -> Result<Sources, CaptureError> {
        let catalog = Catalog::load(&mut Connection::open()?)?;
        Ok(Sources {
            microphone_access: Access::Granted,
            output_access: Access::Granted,
            app_access: Access::Granted,
            microphones: devices(&catalog.microphones),
            outputs: devices(&catalog.outputs),
            apps: catalog.apps(),
        })
    }

    fn open(&self, source: &Source, feed: Feed) -> Result<Box<dyn Stream>, CaptureError> {
        Ok(Box::new(stream::open(source, feed)?))
    }
}

fn devices(endpoints: &Endpoints) -> Vec<Device> {
    let default = endpoints.find(DEFAULT_DEVICE).map(|endpoint| Device {
        id: DEFAULT_DEVICE.into(),
        name: format!("系統預設（{}）", endpoint.name),
    });
    let each = endpoints.all.iter().map(|endpoint| Device {
        id: endpoint.id.clone(),
        name: endpoint.name.clone(),
    });
    default.into_iter().chain(each).collect()
}
