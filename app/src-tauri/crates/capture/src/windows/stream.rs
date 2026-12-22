//! One WASAPI stream. The three kinds of source differ only in how the client is made; reading,
//! timing and closing are the same code.

use std::{
    mem::ManuallyDrop,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread::{self, JoinHandle},
    time::Duration,
};

use windows::{
    Win32::{
        Foundation::WAIT_TIMEOUT,
        Media::{
            Audio::{
                AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR,
                AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_EVENTCALLBACK,
                AUDCLNT_STREAMFLAGS_LOOPBACK, AUDIOCLIENT_ACTIVATION_PARAMS,
                AUDIOCLIENT_ACTIVATION_PARAMS_0, AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK,
                AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS, ActivateAudioInterfaceAsync,
                IActivateAudioInterfaceAsyncOperation, IActivateAudioInterfaceCompletionHandler,
                IActivateAudioInterfaceCompletionHandler_Impl, IAudioCaptureClient, IAudioClient,
                PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE,
                VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK, WAVEFORMATEX, WAVEFORMATEXTENSIBLE,
            },
            KernelStreaming::{KSDATAFORMAT_SUBTYPE_PCM, WAVE_FORMAT_EXTENSIBLE},
            Multimedia::{KSDATAFORMAT_SUBTYPE_IEEE_FLOAT, WAVE_FORMAT_IEEE_FLOAT},
        },
        System::{
            Com::{
                BLOB, CLSCTX_ALL, CoTaskMemFree,
                StructuredStorage::{
                    PROPVARIANT, PROPVARIANT_0, PROPVARIANT_0_0, PROPVARIANT_0_0_0,
                },
            },
            Power::{ES_CONTINUOUS, ES_SYSTEM_REQUIRED, SetThreadExecutionState},
            Threading::{
                AvSetMmThreadCharacteristicsW, CreateEventW, PROCESS_SYNCHRONIZE,
                WaitForSingleObject,
            },
            Variant::VT_BLOB,
        },
    },
    core::{HRESULT, IUnknown, Interface, Ref, implement, w},
};

use super::{
    Com,
    devices::{self, Flow},
    processes::{Handle, Processes},
};
use crate::{
    CaptureError,
    mono::{Encoding, Layout},
    platform::{Feed, HOLE, Health, Stream, Time},
};

/// How much WASAPI keeps for us while the computer is too busy to run the reader. Process loopback
/// ignores it and loses everything beyond 20 ms, so the reader also has to wake up on time. Even
/// then `GetNextPacketSize` was seen to block for up to 235 ms while the recorded app itself opened
/// a stream. That sound is lost inside Windows; all we can do is count it.
const BUFFER: Duration = Duration::from_secs(1);
/// In case the device sends no event.
const READ_EVERY_MS: u32 = 10;
/// A longer hole means that the computer slept, and nothing was there to lose.
const SLEPT: Duration = Duration::from_secs(5);
const ACTIVATION_TIMEOUT: Duration = Duration::from_secs(5);
const WAVE_FORMAT_PCM: u32 = 1;
/// Process loopback has no format of its own and converts to the one we ask for.
const APP_RATE: u32 = 48_000;
const APP_CHANNELS: u16 = 2;

/// What to open, found but not yet opened.
pub(super) enum Target {
    Device {
        flow: Flow,
        chosen: String,
        actual: String,
        name: String,
    },
    App {
        pid: u32,
        process: Handle,
        name: String,
    },
}

/// The part of a target that the reading thread needs.
enum Endpoint {
    Device { flow: Flow, id: String },
    App { pid: u32 },
}

impl Target {
    pub fn device(flow: Flow, chosen: &str) -> Result<Self, CaptureError> {
        let (device, actual) = devices::find(flow, chosen)?;
        Ok(Self::Device {
            flow,
            chosen: chosen.to_owned(),
            actual,
            name: devices::name_of(&device)?,
        })
    }

    pub fn app(pid: u32) -> Result<Self, CaptureError> {
        Ok(Self::App {
            pid,
            process: Handle::process(pid, PROCESS_SYNCHRONIZE)?,
            name: Processes::now()?.name(pid),
        })
    }

    fn endpoint(&self) -> Endpoint {
        match self {
            Self::Device { flow, actual, .. } => Endpoint::Device {
                flow: *flow,
                id: actual.clone(),
            },
            Self::App { pid, .. } => Endpoint::App { pid: *pid },
        }
    }
}

pub(super) struct WasapiStream {
    target: Target,
    closed: Arc<AtomicBool>,
    reader: Option<JoinHandle<()>>,
    _com: Com,
}

impl WasapiStream {
    pub fn open(com: Com, target: Target, feed: Feed) -> Result<Self, CaptureError> {
        let closed = Arc::new(AtomicBool::new(false));
        let (opened, result) = mpsc::sync_channel(1);
        let (endpoint, reader_closed) = (target.endpoint(), closed.clone());
        let reader = thread::Builder::new()
            .name("capture-wasapi".into())
            .spawn(move || {
                let _com = Com::enter();
                match Reader::open(&endpoint) {
                    Ok(reader) => {
                        let _ = opened.send(Ok(()));
                        // The end of this thread is how the supervisor learns of an error.
                        let _ = reader.run(&feed, &reader_closed);
                    }
                    Err(error) => {
                        let _ = opened.send(Err(error));
                    }
                }
            })
            .map_err(|error| CaptureError::Device(error.to_string()))?;
        result
            .recv()
            .unwrap_or_else(|_| Err(CaptureError::Device("the reader panicked".into())))?;
        Ok(Self {
            target,
            closed,
            reader: Some(reader),
            _com: com,
        })
    }
}

impl Stream for WasapiStream {
    fn name(&self) -> String {
        match &self.target {
            Target::Device { name, .. } | Target::App { name, .. } => name.clone(),
        }
    }

    fn health(&mut self) -> Health {
        if self.reader.as_ref().is_none_or(JoinHandle::is_finished) {
            return Health::Lost;
        }
        match &self.target {
            Target::Device {
                flow,
                chosen,
                actual,
                ..
            } => match devices::find(*flow, chosen) {
                Ok((_, best)) if best != *actual => Health::Moved,
                // Without any device the reader ends by itself.
                Ok(_) | Err(_) => Health::Live,
            },
            Target::App { process, .. } => {
                if unsafe { WaitForSingleObject(process.0, 0) } == WAIT_TIMEOUT {
                    Health::Live
                } else {
                    Health::Lost
                }
            }
        }
    }
}

impl Drop for WasapiStream {
    fn drop(&mut self) {
        self.closed.store(true, Ordering::Relaxed);
        if let Some(reader) = self.reader.take() {
            let _ = reader.join();
        }
    }
}

struct Reader {
    client: IAudioClient,
    capture: IAudioCaptureClient,
    ready: Handle,
    rate: u32,
    layout: Layout,
    /// The loopback of an output device pauses whenever nothing plays. A microphone and the
    /// loopback of an app deliver silence too, so a hole between their packets is lost sound.
    never_pauses: bool,
}

impl Reader {
    fn open(endpoint: &Endpoint) -> Result<Self, CaptureError> {
        unsafe {
            match endpoint {
                Endpoint::Device { flow, id } => {
                    let (device, _) = devices::find(*flow, id)?;
                    let client: IAudioClient = device.Activate(CLSCTX_ALL, None)?;
                    let format = MixFormat(client.GetMixFormat()?);
                    let (rate, encoding, channels) = format.read()?;
                    let (flags, layout) = match flow {
                        Flow::Microphone => (0, Layout::microphone(encoding, channels)),
                        Flow::Output => (
                            AUDCLNT_STREAMFLAGS_LOOPBACK,
                            Layout::playback(encoding, channels),
                        ),
                    };
                    let never_pauses = *flow == Flow::Microphone;
                    Self::start(client, format.0, flags, rate, layout, never_pauses)
                }
                Endpoint::App { pid } => {
                    let frame = APP_CHANNELS * size_of::<f32>() as u16;
                    let format = WAVEFORMATEX {
                        wFormatTag: WAVE_FORMAT_IEEE_FLOAT as u16,
                        nChannels: APP_CHANNELS,
                        nSamplesPerSec: APP_RATE,
                        nAvgBytesPerSec: APP_RATE * u32::from(frame),
                        nBlockAlign: frame,
                        wBitsPerSample: 32,
                        cbSize: 0,
                    };
                    let layout = Layout::playback(Encoding::F32, usize::from(APP_CHANNELS));
                    let flags = AUDCLNT_STREAMFLAGS_LOOPBACK;
                    Self::start(app_client(*pid)?, &format, flags, APP_RATE, layout, true)
                }
            }
        }
    }

    unsafe fn start(
        client: IAudioClient,
        format: *const WAVEFORMATEX,
        flags: u32,
        rate: u32,
        layout: Layout,
        never_pauses: bool,
    ) -> Result<Self, CaptureError> {
        let buffer = (BUFFER.as_nanos() / 100) as i64;
        unsafe {
            let flags = flags | AUDCLNT_STREAMFLAGS_EVENTCALLBACK;
            client.Initialize(AUDCLNT_SHAREMODE_SHARED, flags, buffer, 0, format, None)?;
            let ready = Handle(CreateEventW(None, false, false, None)?);
            client.SetEventHandle(ready.0)?;
            let capture = client.GetService()?;
            client.Start()?;
            Ok(Self {
                client,
                capture,
                ready,
                rate,
                layout,
                never_pauses,
            })
        }
    }

    fn run(&self, feed: &Feed, closed: &AtomicBool) -> windows::core::Result<()> {
        unsafe {
            // Both are a help and not a need: a place ahead of ordinary work, and no sleep while
            // the recording runs.
            let _ = AvSetMmThreadCharacteristicsW(w!("Pro Audio"), &mut 0);
            SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED);
        }
        let mut expected = None;
        while !closed.load(Ordering::Relaxed) {
            self.read_all(feed, &mut expected)?;
            unsafe { WaitForSingleObject(self.ready.0, READ_EVERY_MS) };
        }
        self.read_all(feed, &mut expected)
    }

    fn read_all(&self, feed: &Feed, expected: &mut Option<Time>) -> windows::core::Result<()> {
        unsafe {
            while self.capture.GetNextPacketSize()? > 0 {
                let (mut data, mut frames, mut flags) = (std::ptr::null_mut(), 0, 0);
                let mut heard = 0;
                self.capture.GetBuffer(
                    &mut data,
                    &mut frames,
                    &mut flags,
                    None,
                    Some(&mut heard),
                )?;
                let has = |flag: i32| flags & flag as u32 != 0;
                let samples = if has(AUDCLNT_BUFFERFLAGS_SILENT.0) {
                    vec![0.0; frames as usize]
                } else {
                    let bytes = frames as usize * self.layout.frame_bytes();
                    self.layout.to_mono(std::slice::from_raw_parts(data, bytes))
                };
                self.capture.ReleaseBuffer(frames)?;

                let time =
                    (!has(AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR.0)).then(|| Time(heard as i64 * 100));
                if let (true, Some(time), Some(expected)) = (self.never_pauses, time, *expected) {
                    let hole = Duration::from_nanos((time.0 - expected.0).max(0) as u64);
                    if (HOLE..SLEPT).contains(&hole) {
                        feed.report_lost(hole);
                    }
                }
                let length = Duration::from_secs_f64(f64::from(frames) / f64::from(self.rate));
                *expected = time.map(|time| time + length);
                feed.push(time, self.rate, samples);
            }
        }
        Ok(())
    }
}

impl Drop for Reader {
    fn drop(&mut self) {
        let _ = unsafe { self.client.Stop() };
    }
}

/// A format that COM allocated for us.
struct MixFormat(*mut WAVEFORMATEX);

impl MixFormat {
    fn read(&self) -> Result<(u32, Encoding, usize), CaptureError> {
        // The structs are packed, so they are copied out before anything borrows a field.
        let format = unsafe { self.0.read_unaligned() };
        let mut tag = u32::from(format.wFormatTag);
        if tag == WAVE_FORMAT_EXTENSIBLE {
            let extended = unsafe { self.0.cast::<WAVEFORMATEXTENSIBLE>().read_unaligned() };
            let kind = extended.SubFormat;
            if kind == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT {
                tag = WAVE_FORMAT_IEEE_FLOAT;
            } else if kind == KSDATAFORMAT_SUBTYPE_PCM {
                tag = WAVE_FORMAT_PCM;
            }
        }
        let bits = format.wBitsPerSample;
        let encoding = match (tag, bits) {
            (WAVE_FORMAT_IEEE_FLOAT, 32) => Encoding::F32,
            (WAVE_FORMAT_PCM, 16) => Encoding::I16,
            (WAVE_FORMAT_PCM, 24) => Encoding::I24,
            (WAVE_FORMAT_PCM, 32) => Encoding::I32,
            _ => {
                return Err(CaptureError::Device(format!(
                    "unknown sample format {tag}, {bits} bits"
                )));
            }
        };
        Ok((
            format.nSamplesPerSec,
            encoding,
            usize::from(format.nChannels),
        ))
    }
}

impl Drop for MixFormat {
    fn drop(&mut self) {
        unsafe { CoTaskMemFree(Some(self.0.cast_const().cast())) };
    }
}

#[implement(IActivateAudioInterfaceCompletionHandler)]
struct Activated(mpsc::SyncSender<()>);

impl IActivateAudioInterfaceCompletionHandler_Impl for Activated_Impl {
    fn ActivateCompleted(
        &self,
        _operation: Ref<IActivateAudioInterfaceAsyncOperation>,
    ) -> windows::core::Result<()> {
        let _ = self.0.send(());
        Ok(())
    }
}

/// A client that hears only the process `pid` and those it started.
fn app_client(pid: u32) -> Result<IAudioClient, CaptureError> {
    let mut params = AUDIOCLIENT_ACTIVATION_PARAMS {
        ActivationType: AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK,
        Anonymous: AUDIOCLIENT_ACTIVATION_PARAMS_0 {
            ProcessLoopbackParams: AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS {
                TargetProcessId: pid,
                ProcessLoopbackMode: PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE,
            },
        },
    };
    let blob = BLOB {
        cbSize: size_of_val(&params) as u32,
        pBlobData: (&raw mut params).cast(),
    };
    // Dropping a PROPVARIANT frees what it points at, and this one points at our stack.
    let variant = ManuallyDrop::new(PROPVARIANT {
        Anonymous: PROPVARIANT_0 {
            Anonymous: ManuallyDrop::new(PROPVARIANT_0_0 {
                vt: VT_BLOB,
                Anonymous: PROPVARIANT_0_0_0 { blob },
                ..Default::default()
            }),
        },
    });
    let (sender, activated) = mpsc::sync_channel(1);
    let handler: IActivateAudioInterfaceCompletionHandler = Activated(sender).into();
    unsafe {
        let operation = ActivateAudioInterfaceAsync(
            VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
            &IAudioClient::IID,
            Some(&*variant),
            &handler,
        )?;
        activated
            .recv_timeout(ACTIVATION_TIMEOUT)
            .map_err(|_| CaptureError::TimedOut)?;
        let mut result = HRESULT(0);
        let mut client: Option<IUnknown> = None;
        operation.GetActivateResult(&mut result, &mut client)?;
        result.ok()?;
        let client = client.ok_or_else(|| CaptureError::Device("no audio client".into()))?;
        Ok(client.cast()?)
    }
}
