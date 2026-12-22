//! The program is put in a job object. Windows ends every process of a job when its last handle
//! closes, which also happens when this process is killed.

use std::os::windows::io::{AsHandle, AsRawHandle, OwnedHandle};
use std::os::windows::process::CommandExt;
use std::process::{Child, Command};
use std::time::Duration;
use windows_sys::Win32::Foundation::{CloseHandle, HANDLE, WAIT_OBJECT_0};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JobObjectBasicProcessIdList,
    JobObjectExtendedLimitInformation, QueryInformationJobObject, SetInformationJobObject,
    TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
};
use windows_sys::Win32::System::Threading::{
    OpenProcess, WaitForMultipleObjects, WaitForSingleObject, CREATE_NO_WINDOW, INFINITE,
    PROCESS_SYNCHRONIZE,
};

use super::{spawn_piped, Watch};

/// How long the processes of a job that was told to end get to exit.
const GONE_WITHIN: Duration = Duration::from_secs(5);

pub struct Family {
    child: Child,
    job: Job,
}

impl Family {
    /// A program that cannot be put in a job is ended and reported as one that did not start, since
    /// it could outlive this process.
    pub fn spawn(cmd: &mut Command) -> std::io::Result<(Family, Watch)> {
        let (mut child, stdout, stderr) = spawn_piped(cmd.creation_flags(CREATE_NO_WINDOW))?;
        let held =
            Job::holding(&child).and_then(|job| Ok((job, child.as_handle().try_clone_to_owned()?)));
        match held {
            Ok((job, process)) => {
                let watch = Watch {
                    stdout,
                    stderr,
                    exit: Exit(process),
                };
                Ok((Family { child, job }, watch))
            }
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                Err(error)
            }
        }
    }

    /// Returns once every program has exited, so that none still has a file open that an installer is
    /// about to replace.
    pub fn end(mut self) {
        // The job is ended while the program lives. The backend may tie its programs to a job of its
        // own, which Windows closes as soon as the backend dies. They then leave this job's list
        // before they have exited, and cannot be waited on.
        self.job.end();
        let _ = self.child.wait();
    }
}

pub struct Exit(OwnedHandle);

impl Exit {
    pub fn wait(self) {
        // SAFETY: the handle is open until `self` is dropped.
        unsafe { WaitForSingleObject(self.0.as_raw_handle() as HANDLE, INFINITE) };
    }
}

struct Job(HANDLE);

// SAFETY: a job handle is a kernel object id that any thread may use or close.
unsafe impl Send for Job {}

impl Job {
    fn holding(child: &Child) -> std::io::Result<Job> {
        // SAFETY: plain Win32 calls, with a live process handle owned by `child`.
        unsafe {
            let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if handle.is_null() {
                return Err(std::io::Error::last_os_error());
            }
            let job = Job(handle);
            if job.limit(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
                && AssignProcessToJobObject(handle, child.as_raw_handle() as HANDLE) != 0
            {
                Ok(job)
            } else {
                Err(std::io::Error::last_os_error())
            }
        }
    }

    /// Sets the job's limits to `flags`, where a limit on active processes means one.
    fn limit(&self, flags: u32) -> bool {
        // SAFETY: a zeroed, correctly sized info struct for a live job handle.
        unsafe {
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = flags;
            info.BasicLimitInformation.ActiveProcessLimit = 1;
            SetInformationJobObject(
                self.0,
                JobObjectExtendedLimitInformation,
                (&raw const info).cast(),
                std::mem::size_of_val(&info) as u32,
            ) != 0
        }
    }

    fn end(&self) {
        // From here on no process of the job can start another, so the list below is complete.
        self.limit(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_ACTIVE_PROCESS);
        // The job stops counting a process before the process has exited, so each one is waited on.
        let running: Vec<HANDLE> = self
            .processes()
            .into_iter()
            // SAFETY: opening a process by id only to wait on it.
            .map(|id| unsafe { OpenProcess(PROCESS_SYNCHRONIZE, 0, id) })
            .filter(|handle| !handle.is_null())
            .collect();
        // SAFETY: the job handle is live until `self` is dropped, and each process handle is closed
        // once, after the wait.
        unsafe {
            TerminateJobObject(self.0, 1);
            let count = running.len() as u32;
            let within = GONE_WITHIN.as_millis() as u32;
            if count > 0
                && WaitForMultipleObjects(count, running.as_ptr(), 1, within)
                    >= WAIT_OBJECT_0 + count
            {
                eprintln!("programs of the backend are still ending after {GONE_WITHIN:?}");
            }
            for handle in running {
                CloseHandle(handle);
            }
        }
    }

    /// The ids of the processes in the job, at most 64, which is what one wait takes.
    fn processes(&self) -> Vec<u32> {
        #[repr(C)]
        struct List {
            assigned: u32,
            listed: u32,
            ids: [usize; 64],
        }
        // SAFETY: `List` is laid out as JOBOBJECT_BASIC_PROCESS_ID_LIST with room for 64 ids, and its
        // size is passed.
        unsafe {
            let mut list: List = std::mem::zeroed();
            let size = std::mem::size_of_val(&list) as u32;
            QueryInformationJobObject(
                self.0,
                JobObjectBasicProcessIdList,
                (&raw mut list).cast(),
                size,
                std::ptr::null_mut(),
            );
            list.ids[..list.listed as usize]
                .iter()
                .map(|id| *id as u32)
                .collect()
        }
    }
}

impl Drop for Job {
    fn drop(&mut self) {
        // SAFETY: the handle was created in `holding` and is closed once.
        unsafe { CloseHandle(self.0) };
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::{Path, PathBuf};
    use std::process::Stdio;
    use std::time::Instant;

    /// Handles on running processes, taken before they are told to end.
    struct Watched(Vec<HANDLE>);

    impl Watched {
        fn new(ids: &[u32]) -> Watched {
            let handles: Vec<_> = ids
                .iter()
                // SAFETY: opening a process by id only to wait on it.
                .map(|id| unsafe { OpenProcess(PROCESS_SYNCHRONIZE, 0, *id) })
                .collect();
            assert!(
                handles.iter().all(|handle| !handle.is_null()),
                "a program ended before it was watched"
            );
            Watched(handles)
        }

        fn running(&self) -> usize {
            self.0
                .iter()
                // SAFETY: each handle is open until `self` is dropped.
                .filter(|handle| unsafe { WaitForSingleObject(**handle, 0) } != WAIT_OBJECT_0)
                .count()
        }
    }

    impl Drop for Watched {
        fn drop(&mut self) {
            for handle in &self.0 {
                // SAFETY: each handle came from `OpenProcess` and is closed once.
                unsafe { CloseHandle(*handle) };
            }
        }
    }

    /// The folder in which a stand-in backend says what it started. The `stand_in_` tests below are
    /// its parts: each is run by this test program, started again, and does nothing without it.
    const STAND_IN: &str = "MMA_TEST_STAND_IN";

    fn part(name: &str) -> Command {
        let mut cmd = Command::new(std::env::current_exe().unwrap());
        cmd.args([
            &format!("family::imp::tests::{name}"),
            "--exact",
            "--ignored",
        ]);
        cmd.stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        cmd
    }

    fn wait_for(file: &Path) {
        let deadline = Instant::now() + Duration::from_secs(60);
        while !file.exists() {
            assert!(
                Instant::now() < deadline,
                "{} never appeared",
                file.display()
            );
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    /// As a venv's `python.exe` does: starts the interpreter in a job that ends with the launcher.
    #[test]
    #[ignore = "a part of the stand-in backend"]
    fn stand_in_launcher() {
        if std::env::var_os(STAND_IN).is_none() {
            return;
        }
        let mut interpreter = part("stand_in_backend").spawn().unwrap();
        let _tied = Job::holding(&interpreter).unwrap();
        let _ = interpreter.wait();
    }

    /// As the backend does with its model programs: starts some, each tied to a job that Windows
    /// closes when this process dies.
    #[test]
    #[ignore = "a part of the stand-in backend"]
    fn stand_in_backend() {
        let Some(dir) = std::env::var_os(STAND_IN).map(PathBuf::from) else {
            return;
        };
        let programs: Vec<Child> = (0..3)
            .map(|_| part("stand_in_program").spawn().unwrap())
            .collect();
        let _tied: Vec<_> = programs.iter().map(|p| Job::holding(p).unwrap()).collect();
        for program in &programs {
            wait_for(&dir.join(program.id().to_string()));
        }
        let ids: Vec<String> = programs.iter().map(|p| p.id().to_string()).collect();
        std::fs::write(dir.join("ids.part"), ids.join(" ")).unwrap();
        std::fs::rename(dir.join("ids.part"), dir.join("ids")).unwrap();
        std::thread::sleep(Duration::from_secs(60));
    }

    /// A program with enough memory that Windows takes a while to end it, as it does a model server.
    #[test]
    #[ignore = "a part of the stand-in backend"]
    fn stand_in_program() {
        let Some(dir) = std::env::var_os(STAND_IN).map(PathBuf::from) else {
            return;
        };
        let mut held = vec![0u8; 200 << 20];
        for page in held.chunks_mut(4096) {
            page[0] = 1;
        }
        std::fs::write(dir.join(std::process::id().to_string()), "").unwrap();
        std::thread::sleep(Duration::from_secs(60));
        std::hint::black_box(&held);
    }

    /// Run for a backend of one process, as packaged, and for one below a launcher.
    #[test]
    fn end_returns_once_every_program_the_backend_started_is_gone() {
        for first in ["stand_in_backend", "stand_in_launcher"] {
            let dir = std::env::temp_dir().join(format!("mma-{first}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).unwrap();
            let (family, _watch) = Family::spawn(part(first).env(STAND_IN, &dir)).unwrap();
            wait_for(&dir.join("ids"));
            let ids: Vec<u32> = std::fs::read_to_string(dir.join("ids"))
                .unwrap()
                .split(' ')
                .map(|id| id.parse().unwrap())
                .collect();
            let watched = Watched::new(&ids);
            assert_eq!(watched.running(), 3);

            family.end();

            let running = watched.running();
            let _ = std::fs::remove_dir_all(&dir);
            assert_eq!(
                running, 0,
                "{first}: programs still ran when end() returned"
            );
        }
    }
}
