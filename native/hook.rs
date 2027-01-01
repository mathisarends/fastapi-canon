use std::fs;
use std::process::Command;

#[test]
fn committed_inputs_are_checked_again_in_the_same_worker() {
    let project = tempfile::tempdir().unwrap();
    let cache = tempfile::tempdir().unwrap();
    let root = project.path();
    let config = root.join("fastapi-canon.toml");
    let source = root.join("api.py");
    let settings = "[checks.structure]\nselect = ['naming']\nfail-on = 'warning'\n\
                    [checks.errors]\nroots = ['.']\nfail-on = 'warning'\n\
                    [checks.composition]\napp = 'missing:app'\n";
    fs::write(&config, settings).unwrap();
    fs::write(
        &source,
        "from fastapi_canon import Router\nrouter = Router()",
    )
    .unwrap();

    let mut hook = Command::new(env!("CARGO_BIN_EXE_fastapi-canon-check"));
    hook.current_dir(root)
        .env_remove("CI")
        .env("GIT_AUTHOR_DATE", "@1800000000 +0000")
        .env("GIT_COMMITTER_DATE", "@1800000000 +0000")
        .env("XDG_CACHE_HOME", cache.path())
        .env("LOCALAPPDATA", cache.path())
        .env(
            "VIRTUAL_ENV",
            std::env::current_dir().unwrap().join(".venv"),
        );
    #[cfg(windows)]
    let first = run_with_inherited_handle(&mut hook, &root.join("runner.lock"));
    #[cfg(not(windows))]
    let first = hook.output().unwrap();
    assert!(first.status.success(), "{first:?}");
    let sessions = cache.path().join("fastapi-canon/check-v1");
    let path = fs::read_dir(&sessions)
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path();
    let session = fs::read(&path).unwrap();

    let timestamp = source.metadata().unwrap().modified().unwrap();
    fs::write(
        &source,
        "from fastapi_canon import Router\norders = Router()",
    )
    .unwrap();
    fs::File::options()
        .write(true)
        .open(&source)
        .unwrap()
        .set_modified(timestamp)
        .unwrap();
    let warning = hook
        .env("GIT_AUTHOR_DATE", "@1800000250 +0000")
        .env("GIT_COMMITTER_DATE", "@1800000250 +0000")
        .output()
        .unwrap();
    assert_eq!(warning.status.code(), Some(1), "{warning:?}");
    assert!(String::from_utf8_lossy(&warning.stdout).contains("naming/router-name"));
    assert_eq!(fs::read_dir(&sessions).unwrap().count(), 1);
    fs::write(&config, settings.replace("warning", "error")).unwrap();
    assert!(hook.output().unwrap().status.success());

    fs::write(&config, settings).unwrap();
    let service = root.join("service.py");
    let raising = "class Missing(Exception): pass\ndef find() -> None: raise Missing()";
    fs::write(&service, raising).unwrap();
    fs::write(
        &source,
        "from fastapi_canon import Router\nfrom service import find\n\
         router = Router()\n@router.get('/')\ndef show() -> None: find()",
    )
    .unwrap();
    let missing = hook.output().unwrap();
    assert_eq!(missing.status.code(), Some(1), "{missing:?}");
    assert!(String::from_utf8_lossy(&missing.stdout).contains("CAN002"));
    fs::write(&service, raising.replace("raise Missing()", "pass")).unwrap();
    assert!(hook.output().unwrap().status.success());
    fs::remove_file(&service).unwrap();

    fs::write(&source, "invalid syntax!").unwrap();
    let invalid = hook.output().unwrap();
    assert_eq!(invalid.status.code(), Some(2), "{invalid:?}");
    assert!(String::from_utf8_lossy(&invalid.stderr).contains("api.py"));
    assert_eq!(fs::read(&path).unwrap(), session);

    fs::write(&path, "broken").unwrap();
    fs::remove_file(&source).unwrap();
    let empty = hook.output().unwrap();
    assert!(empty.status.success(), "{empty:?}");
    assert!(String::from_utf8_lossy(&empty.stdout).contains("Checked 0 modules"));
    assert_ne!(fs::read(path).unwrap(), session);

    let direct = hook.env("CI", "1").output().unwrap();
    assert_eq!(direct.status.code(), empty.status.code());
    assert_eq!(
        String::from_utf8_lossy(&direct.stdout).replace("\r\n", "\n"),
        String::from_utf8_lossy(&empty.stdout)
    );
}

#[cfg(windows)]
fn run_with_inherited_handle(hook: &mut Command, path: &std::path::Path) -> std::process::Output {
    use std::os::windows::{fs::OpenOptionsExt, io::AsRawHandle};
    use windows_sys::Win32::Foundation::{HANDLE_FLAG_INHERIT, SetHandleInformation};
    let lock = fs::File::options()
        .write(true)
        .create_new(true)
        .share_mode(0)
        .open(path)
        .unwrap();
    // SAFETY: the test owns this handle until after the hook exits.
    let changed = unsafe {
        SetHandleInformation(
            lock.as_raw_handle(),
            HANDLE_FLAG_INHERIT,
            HANDLE_FLAG_INHERIT,
        )
    };
    assert_ne!(changed, 0);
    let output = hook.output().unwrap();
    drop(lock);
    fs::File::open(path).expect("the background worker retained the runner's handle");
    output
}
