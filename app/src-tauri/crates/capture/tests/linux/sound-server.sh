#!/bin/sh
# A sound server with virtual devices, for the tests on Linux. Run it in a container, never on a
# computer that is in use: it starts and kills the sound server of the current user.
#
#   sound-server.sh start | stop | devices
set -eu
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/runtime-$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

wait_for_server() {
    for _ in $(seq 100); do
        if timeout 2 pactl info >/dev/null 2>&1; then return 0; fi
        sleep 0.1
    done
    echo "the sound server did not start" >&2
    exit 1
}

start() {
    if command -v pipewire >/dev/null; then
        [ -S "$XDG_RUNTIME_DIR/bus" ] ||
            dbus-daemon --session --address="$DBUS_SESSION_BUS_ADDRESS" --fork --nopidfile
        for program in pipewire wireplumber pipewire-pulse; do
            setsid "$program" >"/tmp/$program.log" 2>&1 &
            sleep 0.3
        done
    else
        setsid pulseaudio --daemonize=no --exit-idle-time=-1 --log-target=file:/tmp/pulseaudio.log \
            >/dev/null 2>&1 &
    fi
    wait_for_server
}

stop() {
    for program in pipewire-pulse wireplumber pipewire pulseaudio; do
        pkill -9 -x "$program" || true
    done
    rm -f "$XDG_RUNTIME_DIR"/pulse/pid "$XDG_RUNTIME_DIR"/pulse/native
}

# Two speakers, and a microphone that hears what is played on `room`.
devices() {
    pactl load-module module-null-sink sink_name=speakers sink_properties=device.description=Speakers
    pactl load-module module-null-sink sink_name=headset sink_properties=device.description=Headset
    pactl load-module module-null-sink sink_name=room sink_properties=device.description=Room
    pactl load-module module-remap-source master=room.monitor source_name=mic \
        source_properties=device.description=Microphone
    pactl set-default-sink speakers
    pactl set-default-source mic
}

"$1"
