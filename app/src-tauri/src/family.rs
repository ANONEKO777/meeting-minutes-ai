//! A program together with every program it starts. They end together, on `end` and when this
//! process is killed.

#[cfg(unix)]
#[path = "family/unix.rs"]
mod imp;
#[cfg(windows)]
#[path = "family/windows.rs"]
mod imp;

pub use imp::Family;

use std::process::{Child, ChildStderr, ChildStdout, Command, Stdio};

/// What tells how the first program of a family is doing.
pub struct Watch {
    pub stdout: ChildStdout,
    pub stderr: ChildStderr,
    pub exit: imp::Exit,
}

/// Starts `cmd` with its output going to this process.
fn spawn_piped(cmd: &mut Command) -> std::io::Result<(Child, ChildStdout, ChildStderr)> {
    let mut child = cmd.stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
    let stdout = child.stdout.take().expect("piped above");
    let stderr = child.stderr.take().expect("piped above");
    Ok((child, stdout, stderr))
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    /// A program that keeps running until it is ended.
    pub(crate) fn long_lived() -> Command {
        let mut cmd = if cfg!(windows) {
            let mut cmd = Command::new("ping");
            cmd.args(["-n", "60", "127.0.0.1"]);
            cmd
        } else {
            let mut cmd = Command::new("sleep");
            cmd.arg("60");
            cmd
        };
        cmd.stdin(Stdio::null());
        cmd
    }

    #[test]
    fn a_program_that_cannot_start_is_an_error() {
        assert!(Family::spawn(&mut Command::new("no-such-program-here")).is_err());
    }
}
