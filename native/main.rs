use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::env;
use std::ffi::OsString;
use std::fs;
use std::io::{self, BufRead, BufReader, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{self, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const STARTUP: Duration = Duration::from_secs(3);
const REQUEST: Duration = Duration::from_secs(10);
const MAX_REPLY: usize = 32 * 1024 * 1024;

#[derive(Deserialize)]
struct Endpoint {
    port: u16,
    token: String,
    proof: String,
}

#[derive(Deserialize)]
struct Report {
    proof: String,
    status: i32,
    stdout: String,
    stderr: String,
}

fn python() -> PathBuf {
    let executable = if cfg!(windows) {
        "Scripts/python.exe"
    } else {
        "bin/python"
    };
    let local = Path::new(".venv").join(executable);
    if local.is_file() {
        return env::current_dir().unwrap_or_default().join(local);
    }
    if let Some(venv) = env::var_os("VIRTUAL_ENV") {
        return PathBuf::from(venv).join(executable);
    }
    PathBuf::from(if cfg!(windows) {
        "python.exe"
    } else {
        "python3"
    })
}

fn session(python: &Path, args: &[OsString]) -> io::Result<PathBuf> {
    let cache = if cfg!(windows) {
        env::var_os("LOCALAPPDATA").map(PathBuf::from)
    } else {
        env::var_os("XDG_CACHE_HOME")
            .map(PathBuf::from)
            .or_else(|| env::var_os("HOME").map(|home| PathBuf::from(home).join(".cache")))
    };
    let dir = cache
        .filter(|p| p.is_absolute())
        .ok_or_else(|| io::Error::other("no user cache directory"))?
        .join("fastapi-canon/structure-v1");
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.recursive(true).create(&dir)?;
    let mut key = Sha256::new();
    for path in [env::current_dir()?, env::current_exe()?, python.to_owned()] {
        key.update(path.as_os_str().as_encoded_bytes());
        key.update([0]);
    }
    for arg in args {
        key.update(arg.as_encoded_bytes());
        key.update([0]);
    }
    key.update([0xff]);
    for (name, value) in env::vars_os().collect::<BTreeMap<_, _>>() {
        key.update(name.as_encoded_bytes());
        key.update([0]);
        key.update(value.as_encoded_bytes());
        key.update([0]);
    }
    Ok(dir.join(format!("{:x}.json", key.finalize())))
}

fn request(path: &Path) -> io::Result<Report> {
    let endpoint: Endpoint = serde_json::from_slice(&fs::read(path)?)?;
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, endpoint.port));
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_millis(150))?;
    stream.set_write_timeout(Some(Duration::from_millis(250)))?;
    writeln!(stream, "{}", endpoint.token)?;
    let mut reader = BufReader::new(stream);
    let mut line = Vec::new();
    let deadline = Instant::now() + REQUEST;
    loop {
        let remaining = deadline
            .checked_duration_since(Instant::now())
            .ok_or_else(|| io::Error::other("hook worker timed out"))?;
        reader.get_ref().set_read_timeout(Some(remaining))?;
        let chunk = reader.fill_buf()?;
        if chunk.is_empty() || line.len() + chunk.len() > MAX_REPLY {
            return Err(io::Error::other("invalid hook worker reply"));
        }
        line.extend_from_slice(chunk);
        let len = chunk.len();
        reader.consume(len);
        if line.ends_with(b"\n") {
            break;
        }
    }
    let report: Report = serde_json::from_slice(&line)?;
    if report.proof != endpoint.proof || !(0..=2).contains(&report.status) {
        return Err(io::Error::other("unexpected hook worker"));
    }
    Ok(report)
}

#[cfg(windows)]
fn detach_pipes(command: &mut Command) {
    use std::os::windows::{io::AsRawHandle, process::CommandExt};
    use windows_sys::Win32::Foundation::{HANDLE_FLAG_INHERIT, SetHandleInformation};
    // Rust can pass the original pipe handles to the worker even with null stdio.
    // SAFETY: the standard streams remain open and only inheritance is changed.
    for handle in [
        io::stdin().as_raw_handle(),
        io::stdout().as_raw_handle(),
        io::stderr().as_raw_handle(),
    ] {
        unsafe { SetHandleInformation(handle, HANDLE_FLAG_INHERIT, 0) };
    }
    command.creation_flags(0x08000000); // CREATE_NO_WINDOW
}

fn check(python: &Path, args: &[OsString]) -> io::Result<Report> {
    let path = session(python, args)?;
    if let Ok(result) = request(&path) {
        return Ok(result);
    }
    let mut command = Command::new(python);
    #[cfg(windows)]
    detach_pipes(&mut command);
    let mut child = command
        .args(["-I", "-m", "fastapi_canon.cli.hook"])
        .arg(&path)
        .arg(env::current_dir()?)
        .args(args)
        .current_dir(path.parent().unwrap())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()?;
    let deadline = Instant::now() + STARTUP;
    while Instant::now() < deadline && child.try_wait()?.is_none() {
        if path.is_file()
            && let Ok(result) = request(&path)
        {
            return Ok(result);
        }
        thread::sleep(Duration::from_millis(10));
    }
    let _ = child.kill();
    let _ = child.wait();
    Err(io::Error::other("could not start hook worker"))
}

fn run() -> io::Result<i32> {
    let python = python();
    let args: Vec<_> = env::args_os().skip(1).collect();
    if env::var_os("CI").is_none()
        && let Ok(report) = check(&python, &args)
    {
        io::stdout().write_all(report.stdout.as_bytes())?;
        io::stderr().write_all(report.stderr.as_bytes())?;
        return Ok(report.status);
    }
    let status = Command::new(python)
        .args(["-I", "-m", "fastapi_canon", "check", "structure"])
        .args(args)
        .status()?;
    Ok(status.code().unwrap_or(2))
}

fn main() {
    process::exit(run().unwrap_or_else(|error| {
        eprintln!("fastapi-canon-structure: {error}");
        2
    }));
}
