//! What the sound server has at one moment.

use std::ffi::CString;

use pulseaudio::protocol::{
    ClientInfo, Command, Prop, Props, ServerInfo, SinkInfo, SinkInputInfo, SourceInfo,
};

use super::connection::Connection;
use crate::{App, CaptureError, DEFAULT_DEVICE};

pub(super) struct Catalog {
    pub microphones: Endpoints,
    pub outputs: Endpoints,
    /// Everything that apps play now, or hold paused.
    playing: Vec<Playing>,
    /// The apps that have a connection to the server, whether they play or not.
    connected: Vec<String>,
}

/// The devices of one direction.
pub(super) struct Endpoints {
    pub all: Vec<Endpoint>,
    default: Option<String>,
}

pub(super) struct Endpoint {
    /// The server's name for it. It stays the same when the device is plugged in again.
    pub id: String,
    pub name: String,
    /// The source to record from. For an output it is the monitor.
    pub source: String,
}

struct Playing {
    input: u32,
    app: String,
    label: Option<String>,
    paused: bool,
}

impl Endpoints {
    /// The device to record for `id` now. A chosen device that is gone gives the default one.
    pub fn find(&self, id: &str) -> Option<&Endpoint> {
        let named = |name: &str| self.all.iter().find(|endpoint| endpoint.id == name);
        named(id)
            .filter(|_| id != DEFAULT_DEVICE)
            .or_else(|| self.default.as_deref().and_then(named))
            .or_else(|| self.all.first())
    }
}

impl Catalog {
    pub fn load(connection: &mut Connection) -> Result<Self, CaptureError> {
        let server = connection.request(&Command::GetServerInfo)?;
        // Changes reported until here are in what follows.
        connection.forget_changes();
        Ok(Self::new(
            &server,
            &connection.request::<Vec<_>>(&Command::GetSourceInfoList)?,
            &connection.request::<Vec<_>>(&Command::GetSinkInfoList)?,
            &connection.request::<Vec<_>>(&Command::GetSinkInputInfoList)?,
            &connection.request::<Vec<_>>(&Command::GetClientInfoList)?,
        ))
    }

    fn new(
        server: &ServerInfo,
        sources: &[SourceInfo],
        sinks: &[SinkInfo],
        inputs: &[SinkInputInfo],
        clients: &[ClientInfo],
    ) -> Self {
        let microphones = sources
            .iter()
            .filter(|source| source.monitor_of_sink_index.is_none())
            .map(|source| Endpoint {
                id: text(&source.name),
                name: text(source.description.as_ref().unwrap_or(&source.name)),
                source: text(&source.name),
            })
            .collect();
        let outputs = sinks
            .iter()
            .filter_map(|sink| {
                Some(Endpoint {
                    id: text(&sink.name),
                    name: text(sink.description.as_ref().unwrap_or(&sink.name)),
                    source: text(sink.monitor_source_name.as_ref()?),
                })
            })
            .collect();
        let playing = inputs
            .iter()
            .filter_map(|input| {
                // What the server itself moves between devices has no client.
                let client = clients
                    .iter()
                    .find(|client| Some(client.index) == input.client_index)?;
                Some(Playing {
                    input: input.index,
                    app: app_id(&input.props).or_else(|| app_id(&client.props))?,
                    label: property(&input.props, Prop::ApplicationName)
                        .or_else(|| property(&client.props, Prop::ApplicationName)),
                    paused: input.corked,
                })
            })
            .collect();
        Self {
            microphones: Endpoints {
                all: microphones,
                default: server.default_source_name.as_ref().map(text),
            },
            outputs: Endpoints {
                all: outputs,
                default: server.default_sink_name.as_ref().map(text),
            },
            playing,
            connected: clients
                .iter()
                .filter_map(|client| app_id(&client.props))
                .collect(),
        }
    }

    pub fn apps(&self) -> Vec<App> {
        let mut apps: Vec<App> = Vec::new();
        for stream in &self.playing {
            match apps.iter_mut().find(|app| app.id == stream.app) {
                Some(app) => app.playing |= !stream.paused,
                None => apps.push(App {
                    id: stream.app.clone(),
                    name: self.app_name(&stream.app),
                    playing: !stream.paused,
                }),
            }
        }
        apps
    }

    pub fn app_name(&self, app: &str) -> String {
        self.playing
            .iter()
            .filter(|stream| stream.app == app)
            .filter_map(|stream| stream.label.as_deref())
            .find(|label| names_an_app(label, app))
            .unwrap_or(app)
            .to_owned()
    }

    /// The server's numbers of all streams of one app.
    pub fn of_app(&self, app: &str) -> Vec<u32> {
        let own = self.playing.iter().filter(|stream| stream.app == app);
        own.map(|stream| stream.input).collect()
    }

    pub fn is_running(&self, app: &str) -> bool {
        self.connected.iter().any(|known| known == app)
            || self.playing.iter().any(|stream| stream.app == app)
    }
}

/// The program's file name. All processes of a browser or of Discord share it, and it is the same
/// after a restart. Process ids are neither, and mean nothing when they come from a sandbox.
fn app_id(properties: &Props) -> Option<String> {
    property(properties, Prop::ApplicationProcessBinary)
        .or_else(|| property(properties, Prop::ApplicationName))
}

/// Some apps show the name of the library they play with. Then the program's name says more.
fn names_an_app(label: &str, binary: &str) -> bool {
    match label {
        "WEBRTC VoiceEngine" => false,
        "Chromium" => binary.starts_with("chrom"),
        _ => !label.starts_with("ALSA plug-in"),
    }
}

fn property(properties: &Props, key: Prop) -> Option<String> {
    let value = properties.get(key)?;
    let value = String::from_utf8_lossy(value.strip_suffix(&[0]).unwrap_or(value));
    (!value.is_empty()).then(|| value.into_owned())
}

fn text(value: &CString) -> String {
    value.to_string_lossy().into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn properties(name: &str, binary: &str) -> Props {
        let mut properties = Props::new();
        for (key, value) in [
            (Prop::ApplicationName, name),
            (Prop::ApplicationProcessBinary, binary),
        ] {
            if !value.is_empty() {
                properties.set(key, CString::new(value).unwrap());
            }
        }
        properties
    }

    fn client(index: u32, name: &str, binary: &str) -> ClientInfo {
        ClientInfo {
            index,
            props: properties(name, binary),
            ..ClientInfo::default()
        }
    }

    fn input(index: u32, client: Option<u32>, name: &str, corked: bool) -> SinkInputInfo {
        SinkInputInfo {
            index,
            client_index: client,
            corked,
            props: properties(name, ""),
            ..SinkInputInfo::default()
        }
    }

    fn source(name: &str, monitor_of: Option<u32>) -> SourceInfo {
        SourceInfo {
            name: CString::new(name).unwrap(),
            description: Some(CString::new(format!("The {name}")).unwrap()),
            monitor_of_sink_index: monitor_of,
            ..SourceInfo::default()
        }
    }

    fn with_apps(inputs: &[SinkInputInfo], clients: &[ClientInfo]) -> Catalog {
        Catalog::new(&ServerInfo::default(), &[], &[], inputs, clients)
    }

    fn with_microphones(default: &str, sources: &[SourceInfo]) -> Catalog {
        let server = ServerInfo {
            default_source_name: Some(CString::new(default).unwrap()),
            ..ServerInfo::default()
        };
        Catalog::new(&server, sources, &[], &[], &[])
    }

    #[test]
    fn the_processes_of_one_app_are_one_app() {
        let mut streams = [
            input(1, Some(10), "WEBRTC VoiceEngine", false),
            input(2, Some(11), "Chromium", true),
            input(3, Some(12), "Firefox", true),
        ];
        streams[0].props = properties("WEBRTC VoiceEngine", "Discord");
        streams[1].props = properties("Chromium", "Discord");
        streams[2].props = properties("Firefox", "firefox");
        let clients = [
            client(10, "WEBRTC VoiceEngine", "Discord"),
            client(11, "Chromium", "Discord"),
            client(12, "Firefox", "firefox"),
        ];
        let catalog = with_apps(&streams, &clients);
        let app = |id: &str, name: &str, playing| App {
            id: id.into(),
            name: name.into(),
            playing,
        };
        assert_eq!(
            catalog.apps(),
            [
                app("Discord", "Discord", true),
                app("firefox", "Firefox", false)
            ]
        );
        assert_eq!(catalog.of_app("Discord"), [1, 2]);
    }

    #[test]
    fn what_the_server_moves_by_itself_is_no_app() {
        assert!(
            with_apps(&[input(1, None, "Loopback", false)], &[])
                .apps()
                .is_empty()
        );
    }

    #[test]
    fn an_app_without_a_stream_still_runs() {
        let catalog = with_apps(&[], &[client(10, "Firefox", "firefox")]);
        assert!(catalog.apps().is_empty());
        assert!(catalog.is_running("firefox"));
        assert!(!catalog.is_running("Discord"));
    }

    #[test]
    fn a_monitor_is_never_a_microphone_even_when_it_is_the_default() {
        let monitor = source("speakers.monitor", Some(1));
        let catalog = with_microphones("speakers.monitor", &[monitor.clone(), source("usb", None)]);
        assert_eq!(catalog.microphones.all.len(), 1);
        assert_eq!(catalog.microphones.find("default").unwrap().name, "The usb");
        let none = with_microphones("speakers.monitor", &[monitor]);
        assert!(none.microphones.find("default").is_none());
    }

    #[test]
    fn a_chosen_device_that_is_gone_gives_the_default_one() {
        let both = with_microphones("built-in", &[source("usb", None), source("built-in", None)]);
        assert_eq!(both.microphones.find("usb").unwrap().id, "usb");
        assert_eq!(both.microphones.find("default").unwrap().id, "built-in");
        let without = with_microphones("built-in", &[source("built-in", None)]);
        assert_eq!(without.microphones.find("usb").unwrap().id, "built-in");
    }
}
