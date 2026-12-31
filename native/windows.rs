use std::io;
use std::os::windows::ffi::OsStrExt;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::process::Command;
use windows_sys::Win32::Foundation::{WAIT_OBJECT_0, WAIT_TIMEOUT};
use windows_sys::Win32::System::Threading::{
    CREATE_NO_WINDOW, CreateProcessW, PROCESS_INFORMATION, STARTUPINFOW, TerminateProcess,
    WaitForSingleObject,
};

pub struct Worker(OwnedHandle);

pub fn spawn(command: &Command) -> io::Result<Worker> {
    let program = command.get_program();
    let executable: Vec<_> = program.encode_wide().chain([0]).collect();
    let mut line = String::new();
    for arg in std::iter::once(program).chain(command.get_args()) {
        let value = arg
            .to_str()
            .filter(|s| !s.contains('"'))
            .ok_or_else(|| io::Error::other("use the foreground argument parser"))?;
        if !line.is_empty() {
            line.push(' ');
        }
        line.push('"');
        line.push_str(value);
        // Escape trailing separators before the closing quote, including drive roots.
        line.extend(value.chars().rev().take_while(|&c| c == '\\'));
        line.push('"');
    }
    let mut arguments: Vec<_> = line.encode_utf16().chain([0]).collect();
    let directory: Vec<_> = command
        .get_current_dir()
        .unwrap()
        .as_os_str()
        .encode_wide()
        .chain([0])
        .collect();
    let startup = STARTUPINFOW {
        cb: size_of::<STARTUPINFOW>() as u32,
        ..Default::default()
    };
    let mut process = PROCESS_INFORMATION::default();
    // SAFETY: all buffers are NUL-terminated and alive during the call. Disabling
    // inheritance also closes the runner's pipes that aren't standard streams.
    let created = unsafe {
        CreateProcessW(
            executable.as_ptr(),
            arguments.as_mut_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            0,
            CREATE_NO_WINDOW,
            std::ptr::null(),
            directory.as_ptr(),
            &startup,
            &mut process,
        )
    };
    if created == 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: CreateProcessW returned two valid, uniquely owned handles.
    unsafe {
        drop(OwnedHandle::from_raw_handle(process.hThread));
        Ok(Worker(OwnedHandle::from_raw_handle(process.hProcess)))
    }
}

impl Worker {
    pub fn try_wait(&mut self) -> io::Result<Option<()>> {
        // SAFETY: the process handle lives for the duration of this poll.
        match unsafe { WaitForSingleObject(self.0.as_raw_handle(), 0) } {
            WAIT_OBJECT_0 => Ok(Some(())),
            WAIT_TIMEOUT => Ok(None),
            _ => Err(io::Error::last_os_error()),
        }
    }

    pub fn kill(&mut self) -> io::Result<()> {
        // SAFETY: this is the handle of the child we just started.
        if unsafe { TerminateProcess(self.0.as_raw_handle(), 2) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}
