//! The program leads a process group of its own, and what it starts stays in that group, so one
//! signal reaches all of them. Nothing here ends the group when this process is killed hard. The
//! backend covers that itself: `MMA_PARENT_PID` names this process, and the backend ends when it is
//! gone.

use std::os::unix::process::CommandExt;
use std::process::{Child, Command};
use std::time::{Duration, Instant};

use super::{spawn_piped, Watch};

const PARENT_PID: &str = "MMA_PARENT_PID";

/// How long the group gets to end after SIGTERM before it is killed.
const TERM_GRACE: Duration = Duration::from_secs(2);

pub struct Family {
    child: Child,
}

impl Family {
    pub fn spawn(cmd: &mut Command) -> std::io::Result<(Family, Watch)> {
        cmd.process_group(0)
            .env(PARENT_PID, std::process::id().to_string());
        let (child, stdout, stderr) = spawn_piped(cmd)?;
        let exit = Exit(child.id() as libc::id_t);
        let watch = Watch {
            stdout,
            stderr,
            exit,
        };
        Ok((Family { child }, watch))
    }

    /// SIGTERM to the group so each program can clean up, then SIGKILL once the first program has
    /// ended or `TERM_GRACE` has passed, which also takes any that ignored SIGTERM.
    pub fn end(mut self) {
        // The id is not reused before `wait` below, so the group is still this program's.
        let group = self.child.id() as libc::pid_t;
        // SAFETY: `killpg` takes two integers. A group that is gone makes it fail, as wanted.
        unsafe { libc::killpg(group, libc::SIGTERM) };
        let deadline = Instant::now() + TERM_GRACE;
        while Instant::now() < deadline && !has_exited(self.child.id() as libc::id_t, libc::WNOHANG)
        {
            std::thread::sleep(Duration::from_millis(25));
        }
        // SAFETY: as above.
        unsafe { libc::killpg(group, libc::SIGKILL) };
        let _ = self.child.wait();
    }
}

pub struct Exit(libc::id_t);

impl Exit {
    pub fn wait(self) {
        while !has_exited(self.0, 0) {}
    }
}

/// Whether the child has ended. It stays unreaped, so that its id and its group's stay taken. One
/// that `Family::end` has reaped has ended too. Without `WNOHANG` in `flags` this waits for the end,
/// or for a signal.
fn has_exited(pid: libc::id_t, flags: libc::c_int) -> bool {
    // SAFETY: a zeroed `siginfo_t` is valid, and the call writes only into it.
    unsafe {
        let mut info: libc::siginfo_t = std::mem::zeroed();
        let flags = flags | libc::WEXITED | libc::WNOWAIT;
        if libc::waitid(libc::P_PID, pid, &mut info, flags) == 0 {
            info.si_pid() != 0
        } else {
            std::io::Error::last_os_error().raw_os_error() == Some(libc::ECHILD)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader};

    fn shell(script: &str) -> (Family, String) {
        let mut cmd = Command::new("sh");
        cmd.args(["-c", script]);
        let (family, watch) = Family::spawn(&mut cmd).unwrap();
        let mut line = String::new();
        BufReader::new(watch.stdout).read_line(&mut line).unwrap();
        (family, line.trim().to_owned())
    }

    /// A killed process whose new parent has not reaped it yet still answers `kill`, so its state is
    /// read where the system shows it.
    fn runs(pid: &str) -> bool {
        let ps = Command::new("ps").args(["-o", "stat=", "-p", pid]).output();
        let state = String::from_utf8(ps.unwrap().stdout).unwrap();
        !state.trim().is_empty() && !state.trim().starts_with('Z')
    }

    fn gone(pid: &str) -> bool {
        let deadline = Instant::now() + Duration::from_secs(5);
        while runs(pid) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
        }
        !runs(pid)
    }

    #[test]
    fn ending_a_program_ends_what_it_started() {
        let (family, grandchild) = shell("sleep 60 & echo $!; wait");
        assert!(runs(&grandchild));

        family.end();

        assert!(gone(&grandchild));
    }

    #[test]
    fn what_a_dead_program_left_running_is_ended_too() {
        let (family, grandchild) = shell("sleep 60 & echo $!");

        family.end();

        assert!(gone(&grandchild));
    }

    #[test]
    fn a_program_that_ignores_the_polite_signal_is_killed() {
        let (family, pid) = shell("trap '' TERM; echo $$; while :; do sleep 1; done");

        family.end();

        assert!(gone(&pid));
    }

    #[test]
    fn a_program_is_told_which_process_to_watch() {
        let (family, told) = shell("echo $MMA_PARENT_PID; sleep 60");

        family.end();

        assert_eq!(told, std::process::id().to_string());
    }
}
