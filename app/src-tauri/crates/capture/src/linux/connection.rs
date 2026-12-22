//! One connection to the sound server.

use std::{
    collections::VecDeque,
    io::{self, Cursor, Read},
    os::unix::{fs::MetadataExt, net::UnixStream},
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

use pulseaudio::protocol::{
    AuthParams, AuthReply, Command, CommandReply, CommandTag, DESCRIPTOR_SIZE, MAX_VERSION, Prop,
    Props, ProtocolError, PulseError, SetClientNameReply, SubscriptionMask, TagStructReader,
    read_descriptor, write_command_message,
};

use super::now;
use crate::{CaptureError, platform::Time};

const ANSWER_WITHIN: Duration = Duration::from_secs(5);
/// The server knows the user of a local connection, and then any cookie of this length will do.
const COOKIE_LENGTH: usize = 256;
/// The channel number of messages that are not sound.
const COMMANDS: u32 = u32::MAX;

pub(super) struct Connection {
    socket: UnixStream,
    version: u16,
    next_sequence: u32,
    received: Vec<u8>,
    /// Messages that came in while [`Connection::request`] waited for its answer.
    waiting: VecDeque<Message>,
}

pub(super) enum Message {
    Sound {
        channel: u32,
        bytes: Vec<u8>,
    },
    Answer {
        sequence: u32,
        body: Result<Vec<u8>, PulseError>,
        at: Time,
    },
    /// The server ended a record stream, because its device or its app's stream is gone.
    Ended {
        channel: u32,
    },
    /// Something in the server is no longer as the catalog says.
    Changed,
}

impl Connection {
    pub fn open() -> Result<Self, CaptureError> {
        let runtime_owner = std::fs::metadata("/proc/self").map_or(0, |data| data.uid());
        let addresses = addresses(|name| std::env::var(name).ok(), runtime_owner);
        let socket = connect(&addresses)?;
        socket
            .set_write_timeout(Some(ANSWER_WITHIN))
            .map_err(gone)?;
        let mut connection = Self {
            socket,
            version: MAX_VERSION,
            next_sequence: 0,
            received: Vec::new(),
            waiting: VecDeque::new(),
        };
        let cookie = pulseaudio::cookie_path_from_env()
            .and_then(|path| std::fs::read(path).ok())
            .filter(|cookie| cookie.len() == COOKIE_LENGTH)
            .unwrap_or_else(|| vec![0; COOKIE_LENGTH]);
        let auth: AuthReply = connection.request(&Command::Auth(AuthParams {
            version: MAX_VERSION,
            supports_shm: false,
            supports_memfd: false,
            cookie,
        }))?;
        connection.version = auth.version.min(MAX_VERSION);

        let mut properties = Props::new();
        properties.set(Prop::ApplicationName, c"meeting-minutes-ai");
        let _: SetClientNameReply = connection.request(&Command::SetClientName(properties))?;
        Ok(connection)
    }

    /// Shutting this down ends the connection from another thread.
    pub fn handle(&self) -> Result<UnixStream, CaptureError> {
        self.socket.try_clone().map_err(gone)
    }

    /// Makes the server send [`Message::Changed`].
    pub fn watch(&mut self) -> Result<(), CaptureError> {
        let mask = SubscriptionMask::SINK
            | SubscriptionMask::SOURCE
            | SubscriptionMask::SINK_INPUT
            | SubscriptionMask::CLIENT
            | SubscriptionMask::SERVER;
        self.answer(&Command::Subscribe(mask)).map(drop)
    }

    pub fn forget_changes(&mut self) {
        self.waiting
            .retain(|message| !matches!(message, Message::Changed));
    }

    pub fn send(&mut self, command: &Command) -> Result<u32, CaptureError> {
        let sequence = self.next_sequence;
        self.next_sequence += 1;
        let mut message = Vec::new();
        write_command_message(&mut message, sequence, command, self.version).map_err(garbled)?;
        io::Write::write_all(&mut self.socket, &message).map_err(gone)?;
        Ok(sequence)
    }

    /// Sends a command and waits for its answer.
    pub fn request<R: CommandReply>(&mut self, command: &Command) -> Result<R, CaptureError> {
        let body = self.answer(command)?;
        self.read(&body)
    }

    pub fn read<R: CommandReply>(&self, body: &[u8]) -> Result<R, CaptureError> {
        TagStructReader::new(&mut Cursor::new(body), self.version)
            .read()
            .map_err(garbled)
    }

    fn answer(&mut self, command: &Command) -> Result<Vec<u8>, CaptureError> {
        let asked = self.send(command)?;
        let deadline = Instant::now() + ANSWER_WITHIN;
        loop {
            match self.receive(deadline)?.ok_or(CaptureError::TimedOut)? {
                Message::Answer { sequence, body, .. } if sequence == asked => {
                    return body.map_err(refused);
                }
                other => self.waiting.push_back(other),
            }
        }
    }

    /// The next message, or `None` when there is none until `deadline`.
    pub fn next(&mut self, deadline: Instant) -> Result<Option<Message>, CaptureError> {
        match self.waiting.pop_front() {
            Some(message) => Ok(Some(message)),
            None => self.receive(deadline),
        }
    }

    fn receive(&mut self, deadline: Instant) -> Result<Option<Message>, CaptureError> {
        loop {
            while let Some(message) = self.take_message()? {
                if let Some(message) = self.understand(message)? {
                    return Ok(Some(message));
                }
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Ok(None);
            }
            // A timeout below a microsecond would mean to wait for ever.
            let left = left.max(Duration::from_micros(1));
            self.socket.set_read_timeout(Some(left)).map_err(gone)?;
            let mut chunk = [0; 16 * 1024];
            match self.socket.read(&mut chunk) {
                Ok(0) => return Err(gone(io::ErrorKind::UnexpectedEof.into())),
                Ok(count) => self.received.extend_from_slice(&chunk[..count]),
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => return Ok(None),
                Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                Err(error) => return Err(gone(error)),
            }
        }
    }

    fn take_message(&mut self) -> Result<Option<(u32, Vec<u8>)>, CaptureError> {
        if self.received.len() < DESCRIPTOR_SIZE {
            return Ok(None);
        }
        let descriptor = read_descriptor(&mut &self.received[..]).map_err(garbled)?;
        let end = DESCRIPTOR_SIZE + descriptor.length as usize;
        if self.received.len() < end {
            return Ok(None);
        }
        let body = self.received[DESCRIPTOR_SIZE..end].to_vec();
        self.received.drain(..end);
        Ok(Some((descriptor.channel, body)))
    }

    /// `None` for the server's messages that change nothing here.
    fn understand(&self, (channel, body): (u32, Vec<u8>)) -> Result<Option<Message>, CaptureError> {
        if channel != COMMANDS {
            return Ok(Some(Message::Sound {
                channel,
                bytes: body,
            }));
        }
        let mut cursor = Cursor::new(&body[..]);
        let mut reader = TagStructReader::new(&mut cursor, self.version);
        let tag = reader.read_u32().map_err(garbled)?;
        let sequence = reader.read_u32().map_err(garbled)?;
        let is = |known: CommandTag| tag == known as u32;
        Ok(if is(CommandTag::Reply) {
            let start = cursor.position() as usize;
            Some(Message::Answer {
                sequence,
                body: Ok(body[start..].to_vec()),
                at: now(),
            })
        } else if is(CommandTag::Error) {
            Some(Message::Answer {
                sequence,
                body: Err(reader.read_enum().unwrap_or(PulseError::Unknown)),
                at: now(),
            })
        } else if is(CommandTag::RecordStreamKilled) {
            let channel = reader.read_u32().map_err(garbled)?;
            Some(Message::Ended { channel })
        } else if is(CommandTag::SubscribeEvent) {
            Some(Message::Changed)
        } else {
            None
        })
    }
}

/// Where the server may listen, in the order `libpulse` looks.
fn addresses(variable: impl Fn(&str) -> Option<String>, user: u32) -> Vec<PathBuf> {
    if let Some(servers) = variable("PULSE_SERVER").filter(|servers| !servers.is_empty()) {
        return servers.split_whitespace().filter_map(socket_path).collect();
    }
    let runtime = variable("XDG_RUNTIME_DIR").unwrap_or_else(|| format!("/run/user/{user}"));
    variable("PULSE_RUNTIME_PATH")
        .map(|folder| Path::new(&folder).join("native"))
        .into_iter()
        .chain([Path::new(&runtime).join("pulse/native")])
        .collect()
}

/// The path in one entry of `PULSE_SERVER`, such as `{machine id}unix:/run/user/1000/pulse/native`.
/// A server on another computer has none.
fn socket_path(server: &str) -> Option<PathBuf> {
    let server = server
        .strip_prefix('{')
        .and_then(|rest| rest.split_once('}'))
        .map_or(server, |(_, server)| server);
    let path = server.strip_prefix("unix:").unwrap_or(server);
    path.starts_with('/').then(|| path.into())
}

fn connect(addresses: &[PathBuf]) -> Result<UnixStream, CaptureError> {
    let mut refused = false;
    for address in addresses {
        match UnixStream::connect(address) {
            Ok(socket) => return Ok(socket),
            Err(error) => refused |= error.kind() == io::ErrorKind::PermissionDenied,
        }
    }
    Err(if refused {
        CaptureError::PermissionRefused
    } else {
        CaptureError::Device(
            "找不到音效伺服器。請確認 PipeWire（含 pipewire-pulse）或 PulseAudio 已經安裝並啟動。"
                .into(),
        )
    })
}

fn gone(error: io::Error) -> CaptureError {
    CaptureError::Device(format!("和音效伺服器的連線中斷（{error}）。"))
}

fn garbled(error: ProtocolError) -> CaptureError {
    CaptureError::Device(format!("無法解讀音效伺服器的回應（{error}）。"))
}

fn refused(error: PulseError) -> CaptureError {
    match error {
        PulseError::AccessDenied | PulseError::AuthKey => CaptureError::PermissionRefused,
        PulseError::NoEntity => CaptureError::SourceMissing,
        PulseError::Busy => CaptureError::SourceBusy,
        PulseError::Timeout => CaptureError::TimedOut,
        other => CaptureError::Device(format!("音效伺服器拒絕了要求（{other}）。")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn found(variables: &[(&str, &str)]) -> Vec<String> {
        let variable = |name: &str| {
            let found = variables.iter().find(|(known, _)| *known == name);
            found.map(|(_, value)| value.to_string())
        };
        addresses(variable, 1000)
            .iter()
            .map(|path| path.display().to_string())
            .collect()
    }

    #[test]
    fn the_server_is_looked_for_where_libpulse_does() {
        assert_eq!(found(&[]), ["/run/user/1000/pulse/native"]);
        assert_eq!(
            found(&[
                ("XDG_RUNTIME_DIR", "/tmp/r"),
                ("PULSE_RUNTIME_PATH", "/tmp/p")
            ]),
            ["/tmp/p/native", "/tmp/r/pulse/native"]
        );
        assert_eq!(
            found(&[
                (
                    "PULSE_SERVER",
                    "{0a1b}unix:/a/native tcp:host:4713 /b/native"
                ),
                ("XDG_RUNTIME_DIR", "/tmp/r"),
            ]),
            ["/a/native", "/b/native"]
        );
    }

    #[test]
    fn a_missing_server_is_explained() {
        let error = connect(&["/nowhere/native".into()]).unwrap_err();
        assert_eq!(error.code(), "capture_device");
        assert!(error.to_string().contains("找不到音效伺服器"));
    }
}
