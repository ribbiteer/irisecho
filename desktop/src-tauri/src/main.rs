// SPDX-License-Identifier: AGPL-3.0-or-later
//! IrisEcho desktop shell.
//!
//! The installer carries this shell, a `uv` binary, the IrisEcho core as a
//! Python wheel (with the web UI inside) and the versions of the core's
//! dependencies it was released with. On first launch the shell uses `uv` to
//! create a private Python environment under the data folder and installs the
//! core into it at exactly those versions; later launches reuse it. The shell
//! then starts the core on a free local port and points its window at it.
//! The core watches its stdin: when this shell exits for any reason, the pipe
//! closes and the core (and every engine it started) shuts down.
//!
//! `--runtime` does only the first part, without a window, and prints the
//! environment's Python: the `irisecho` command line on Linux runs it first, so
//! the command line works where the app has never been opened.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::ffi::OsString;
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::{AppHandle, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_dialog::{DialogExt, MessageDialogKind};
use tauri_plugin_opener::OpenerExt;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const PYTHON: &str = "3.12";
const RUNTIME_ONLY: &str = "--runtime";

#[derive(Clone, Serialize, Default)]
struct BootStatus {
    stage: String, // "preparing" | "installing" | "starting" | "ready" | "error"
    message: String,
    lines: Vec<String>,
    /// Also print what happens to stderr (`--runtime`, where there is no splash).
    #[serde(skip)]
    echo: bool,
}

#[derive(Default)]
struct Shell {
    core: Mutex<Option<Child>>,
    status: Arc<Mutex<BootStatus>>,
    /// Where the window began: the splash, to go back to when the core is lost.
    splash: Mutex<Option<tauri::Url>>,
}

// --- paths -------------------------------------------------------------------

fn home() -> PathBuf {
    std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .map(PathBuf::from)
        .unwrap_or_default()
}

/// Must match irisecho_core.paths.data_dir().
fn data_dir() -> PathBuf {
    if let Ok(dir) = std::env::var("IRISECHO_HOME") {
        return PathBuf::from(dir);
    }
    if cfg!(windows) {
        std::env::var("LOCALAPPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(|_| home().join("AppData").join("Local"))
            .join("IrisEcho")
    } else if cfg!(target_os = "macos") {
        home().join("Library").join("Application Support").join("IrisEcho")
    } else {
        std::env::var("XDG_DATA_HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|_| home().join(".local").join("share"))
            .join("irisecho")
    }
}

fn resources(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .resource_dir()
        .map(|d| d.join("resources"))
        .map_err(|e| format!("Could not find the app's resources: {e}"))
}

fn venv_python(venv: &Path) -> PathBuf {
    if cfg!(windows) {
        venv.join("Scripts").join("python.exe")
    } else {
        venv.join("bin").join("python")
    }
}

/// The version in a core package's file name: irisecho_core-0.2.0-py3-none-any.whl -> [0, 2, 0].
fn wheel_version(name: &str) -> Option<Vec<u64>> {
    let rest = name.strip_prefix("irisecho_core-")?.strip_suffix(".whl")?;
    let version = rest.split('-').next()?;
    version.split('.').map(|part| part.parse().ok()).collect()
}

/// The newest core package. An update can leave the previous one beside it (a
/// silent install does not run the old uninstaller), and the folder lists the
/// older one first, so taking the first would keep running the old core.
fn find_wheel(dir: &Path) -> Result<PathBuf, String> {
    fs::read_dir(dir)
        .map_err(|e| format!("Could not read {}: {e}", dir.display()))?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter_map(|p| {
            let version = wheel_version(p.file_name()?.to_str()?)?;
            Some((version, p))
        })
        .max_by(|a, b| a.0.cmp(&b.0))
        .map(|(_, p)| p)
        .ok_or_else(|| "The installer is missing the IrisEcho core package.".to_string())
}

/// The versions of the core's dependencies this installer was released with
/// (`uv export` of the repository's lock, written by scripts/build_desktop.py).
/// Without it the install would take whatever is newest that day, so a missing
/// file is an error, never a reason to install unpinned.
fn find_constraints(dir: &Path) -> Result<PathBuf, String> {
    let path = dir.join("constraints.txt");
    if path.is_file() {
        Ok(path)
    } else {
        Err("The installer is missing the list of package versions for the IrisEcho core \
             (constraints.txt). Install IrisEcho again."
            .to_string())
    }
}

/// `uv pip install` of the core package, every dependency held to its recorded version.
fn install_args(python: &Path, wheel: &Path, constraints: &Path) -> Vec<OsString> {
    let mut args: Vec<OsString> = ["pip", "install", "--python"].iter().map(OsString::from).collect();
    args.push(python.into());
    args.push(wheel.into());
    args.push("--constraint".into());
    args.push(constraints.into());
    args
}

#[cfg(test)]
mod tests {
    use super::wheel_version;

    #[test]
    fn the_core_is_installed_only_with_its_recorded_versions() {
        use super::{find_constraints, install_args};
        use std::path::Path;
        let dir = std::env::temp_dir().join(format!("irisecho-shell-pins-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let missing = find_constraints(&dir).unwrap_err();
        assert!(missing.contains("constraints.txt"));
        std::fs::write(dir.join("constraints.txt"), "anyio==4.0.0\n").unwrap();
        let pins = find_constraints(&dir).unwrap();
        let args = install_args(Path::new("py"), Path::new("core.whl"), &pins);
        let args: Vec<String> = args.iter().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(&args[..5], ["pip", "install", "--python", "py", "core.whl"]);
        assert_eq!(args[5], "--constraint");
        assert_eq!(Path::new(&args[6]), pins);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn newer_core_packages_sort_higher() {
        let old = wheel_version("irisecho_core-0.1.9-py3-none-any.whl").unwrap();
        let new = wheel_version("irisecho_core-0.2.0-py3-none-any.whl").unwrap();
        let ten = wheel_version("irisecho_core-0.1.10-py3-none-any.whl").unwrap();
        assert!(new > old && ten > old && new > ten);
        assert_eq!(wheel_version("uv.exe"), None);
    }

    #[test]
    fn a_missing_connection_is_told_in_plain_words() {
        use super::looks_offline;
        let lines = |l: &[&str]| l.iter().map(|x| x.to_string()).collect::<Vec<_>>();
        assert!(looks_offline(&lines(&[
            "error: Failed to fetch: `https://example.invalid/python.tar.gz`",
            "  Caused by: error sending request for url",
            "  Caused by: dns error: failed to lookup address information",
        ])));
        assert!(!looks_offline(&lines(&["error: No interpreter found for Python 3.12"])));
        assert!(!looks_offline(&[]));
    }

    #[test]
    fn a_large_log_starts_over_and_its_end_can_be_quoted() {
        use super::{log_tail, rotate_log, CORE_LOG_LIMIT};
        let dir = std::env::temp_dir().join(format!("irisecho-shell-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let log = dir.join("core.log");
        let lines: Vec<String> = (0..20).map(|i| format!("line {i}\n")).collect();
        std::fs::write(&log, lines.concat()).unwrap();
        let tail = log_tail(&log);
        assert!(tail.ends_with("line 19") && tail.lines().count() == 8);
        rotate_log(&log);
        assert!(log.exists() && !dir.join("core.log.1").exists());
        std::fs::File::options().write(true).open(&log).unwrap().set_len(CORE_LOG_LIMIT).unwrap();
        rotate_log(&log);
        assert!(!log.exists() && dir.join("core.log.1").exists());
        assert_eq!(log_tail(&log), "");
        std::fs::remove_dir_all(&dir).unwrap();
    }
}

// --- status ------------------------------------------------------------------

fn set_status(status: &Arc<Mutex<BootStatus>>, stage: &str, message: &str) {
    let mut s = status.lock().unwrap();
    if s.echo && !message.is_empty() {
        eprintln!("{message}");
    }
    s.stage = stage.into();
    s.message = message.into();
}

fn push_line(status: &Arc<Mutex<BootStatus>>, line: &str) {
    let line = line.trim();
    if line.is_empty() {
        return;
    }
    let mut s = status.lock().unwrap();
    if s.echo {
        eprintln!("{line}");
    }
    s.lines.push(line.to_string());
    let excess = s.lines.len().saturating_sub(200);
    if excess > 0 {
        s.lines.drain(..excess);
    }
}

// --- processes ---------------------------------------------------------------

fn hide_window(cmd: &mut Command) -> &mut Command {
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    cmd
}

fn uv_command(uv: &Path, data: &Path) -> Command {
    let mut cmd = Command::new(uv);
    cmd.env("UV_CACHE_DIR", data.join("cache").join("uv"))
        .env("UV_PYTHON_INSTALL_DIR", data.join("python"))
        // Never a Python that happens to be on the computer: the environment
        // would break when that one is updated or removed.
        .env("UV_PYTHON_PREFERENCE", "only-managed")
        .env("UV_NO_CONFIG", "1")
        .env("UV_NO_PROGRESS", "1")
        .env_remove("VIRTUAL_ENV");
    hide_window(&mut cmd);
    cmd
}

/// Whether uv's output says it could not reach the network (its first launch needs to
/// download Python). Matched on uv's and the system's wording, and only on these.
fn looks_offline(lines: &[String]) -> bool {
    const SIGNS: [&str; 6] = [
        "dns error",
        "failed to lookup address",
        "error sending request",
        "network is unreachable",
        "no such host is known",
        "tcp connect error",
    ];
    lines.iter().any(|l| {
        let l = l.to_lowercase();
        SIGNS.iter().any(|sign| l.contains(sign))
    })
}

/// Run a command to completion, feeding its output to the splash screen.
fn run_logged(cmd: &mut Command, status: &Arc<Mutex<BootStatus>>) -> Result<(), String> {
    let mut child = cmd
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Could not start {:?}: {e}", cmd.get_program()))?;
    let stderr = child.stderr.take().unwrap();
    let err_status = status.clone();
    let err_thread = thread::spawn(move || {
        for line in BufReader::new(stderr).lines().map_while(Result::ok) {
            push_line(&err_status, &line);
        }
    });
    for line in BufReader::new(child.stdout.take().unwrap())
        .lines()
        .map_while(Result::ok)
    {
        push_line(status, &line);
    }
    let _ = err_thread.join();
    let code = child.wait().map_err(|e| e.to_string())?;
    if code.success() {
        Ok(())
    } else {
        let tail = status.lock().unwrap().lines.iter().rev().take(6).cloned().collect::<Vec<_>>();
        let tail: Vec<String> = tail.into_iter().rev().collect();
        let what = if looks_offline(&tail) {
            "IrisEcho needs the internet the first time it starts, to set itself up. \
             Check the connection and try again."
        } else {
            "Setting up IrisEcho failed."
        };
        Err(format!("{what}\n{}", tail.join("\n")))
    }
}

/// Create (or refresh) the private environment the core runs in, from the
/// installer's resources folder.
fn ensure_runtime(res: &Path, status: &Arc<Mutex<BootStatus>>) -> Result<PathBuf, String> {
    let uv = res.join(if cfg!(windows) { "uv.exe" } else { "uv" });
    let wheel = find_wheel(res)?;
    let data = data_dir();
    let runtime = data.join("runtime");
    let venv = runtime.join(".venv");
    let python = venv_python(&venv);
    let stamp = runtime.join("installed.txt");
    // The app and the command line can start at the same moment: one sets the
    // environment up while the other waits, then finds it ready.
    fs::create_dir_all(&runtime).map_err(|e| e.to_string())?;
    let lock = fs::File::create(runtime.join("install.lock")).map_err(|e| e.to_string())?;
    lock.lock().map_err(|e| format!("Could not lock {}: {e}", runtime.display()))?;
    // Name, size and time: a rebuilt package with the same version still counts as new.
    let meta = fs::metadata(&wheel).map_err(|e| e.to_string())?;
    let modified = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let wanted = format!(
        "{}:{}:{}",
        wheel.file_name().unwrap().to_string_lossy(),
        meta.len(),
        modified
    );

    if python.exists() && fs::read_to_string(&stamp).map(|s| s.trim() == wanted).unwrap_or(false) {
        return Ok(python);
    }

    let constraints = find_constraints(res)?;
    set_status(status, "installing", "Setting up IrisEcho for the first time. This takes a minute.");
    run_logged(
        uv_command(&uv, &data).args(["venv", "--clear", "--python", PYTHON]).arg(&venv),
        status,
    )?;
    run_logged(
        uv_command(&uv, &data).args(install_args(&python, &wheel, &constraints)),
        status,
    )?;
    fs::write(&stamp, &wanted).map_err(|e| e.to_string())?;
    Ok(python)
}

fn free_port() -> Result<u16, String> {
    for port in [7788u16, 0] {
        if let Ok(listener) = TcpListener::bind(("127.0.0.1", port)) {
            return listener.local_addr().map(|a| a.port()).map_err(|e| e.to_string());
        }
    }
    Err("No free local port.".into())
}

const CORE_LOG_LIMIT: u64 = 5 * 1024 * 1024;

fn core_log() -> PathBuf {
    data_dir().join("logs").join("core.log")
}

/// Start the log over once it is large, keeping the one before as core.log.1.
fn rotate_log(path: &Path) {
    if fs::metadata(path).map(|m| m.len() >= CORE_LOG_LIMIT).unwrap_or(false) {
        let mut old = path.as_os_str().to_owned();
        old.push(".1");
        let _ = fs::rename(path, PathBuf::from(old));
    }
}

/// The last few lines of a log, for an error message.
fn log_tail(path: &Path) -> String {
    let Ok(mut file) = fs::File::open(path) else {
        return String::new();
    };
    let len = file.metadata().map(|m| m.len()).unwrap_or(0);
    let _ = file.seek(SeekFrom::Start(len.saturating_sub(4096)));
    let mut bytes = Vec::new();
    let _ = file.read_to_end(&mut bytes);
    let text = String::from_utf8_lossy(&bytes);
    let lines: Vec<&str> = text.lines().filter(|l| !l.trim().is_empty()).collect();
    lines[lines.len().saturating_sub(8)..].join("\n")
}

/// What to say when the core is gone or never came: where the log is, and how it ends.
fn core_failure(what: &str) -> String {
    let log = core_log();
    format!("{what} Details are in {}.\n{}", log.display(), log_tail(&log))
        .trim_end()
        .to_string()
}

fn start_core(python: &Path, status: &Arc<Mutex<BootStatus>>) -> Result<(Child, u16), String> {
    set_status(status, "starting", "Starting IrisEcho");
    let port = free_port()?;
    let logs = data_dir().join("logs");
    fs::create_dir_all(&logs).map_err(|e| e.to_string())?;
    rotate_log(&core_log());
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(core_log())
        .map_err(|e| e.to_string())?;
    let mut cmd = Command::new(python);
    cmd.args(["-m", "irisecho_core", "serve", "--port", &port.to_string(), "--stdin-watch"])
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::piped())
        .stdout(Stdio::from(log.try_clone().map_err(|e| e.to_string())?))
        .stderr(Stdio::from(log));
    hide_window(&mut cmd);
    // The Linux package puts the command line beside the app; the guide for
    // scripts and agents names it instead of the environment's own launcher.
    #[cfg(target_os = "linux")]
    if let Some(cli) = std::env::current_exe()
        .ok()
        .filter(|exe| exe.parent() == Some(Path::new("/usr/bin")))
        .map(|exe| exe.with_file_name("irisecho"))
        .filter(|cli| cli.is_file())
    {
        cmd.env("IRISECHO_CLI", cli);
    }
    let mut child = cmd.spawn().map_err(|e| format!("Could not start IrisEcho: {e}"))?;

    let deadline = Instant::now() + Duration::from_secs(90);
    while Instant::now() < deadline {
        // The core takes the port it is given or stops: it never moves to another one.
        if let Ok(Some(code)) = child.try_wait() {
            return Err(core_failure(&format!("IrisEcho stopped while starting ({code}).")));
        }
        if TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), Duration::from_millis(200)).is_ok() {
            return Ok((child, port));
        }
        thread::sleep(Duration::from_millis(150));
    }
    let _ = child.kill();
    let _ = child.wait();
    Err(core_failure("IrisEcho took too long to start."))
}

/// Watch the running core. If it ends without having been asked to, the page
/// in the window has nothing left to talk to: say so on the splash, where
/// "Try again" and the logs are.
fn watch_core(app: AppHandle, pid: u32) {
    thread::spawn(move || loop {
        thread::sleep(Duration::from_millis(500));
        let shell = app.state::<Shell>();
        let mut core = shell.core.lock().unwrap();
        let code = match core.as_mut() {
            Some(child) if child.id() == pid => match child.try_wait() {
                Ok(None) => continue,
                Ok(Some(code)) => code.to_string(),
                Err(e) => e.to_string(),
            },
            // Stopped on purpose (stop_core took it), or another was started since.
            _ => return,
        };
        *core = None;
        drop(core);
        set_status(
            &shell.status,
            "error",
            &core_failure(&format!("IrisEcho stopped unexpectedly ({code}).")),
        );
        let splash = shell.splash.lock().unwrap().clone();
        if let (Some(win), Some(url)) = (app.get_webview_window("main"), splash) {
            let _ = win.navigate(url);
        }
        return;
    });
}

fn boot(app: AppHandle) {
    thread::spawn(move || {
        let shell = app.state::<Shell>();
        let status = shell.status.clone();
        {
            let mut s = status.lock().unwrap();
            *s = BootStatus {
                stage: "preparing".into(),
                message: "Getting ready".into(),
                ..Default::default()
            };
        }
        let result = resources(&app)
            .and_then(|res| ensure_runtime(&res, &status))
            .and_then(|py| start_core(&py, &status));
        match result {
            Ok((child, port)) => {
                let pid = child.id();
                *shell.core.lock().unwrap() = Some(child);
                watch_core(app.clone(), pid);
                set_status(&status, "ready", "");
                if let Some(win) = app.get_webview_window("main") {
                    let url = tauri::Url::parse(&format!("http://127.0.0.1:{port}/")).unwrap();
                    let _ = win.navigate(url);
                }
            }
            Err(e) => set_status(&status, "error", &e),
        }
    });
}

fn stop_core(app: &AppHandle) {
    let shell = app.state::<Shell>();
    let child = shell.core.lock().unwrap().take();
    if let Some(mut child) = child {
        drop(child.stdin.take()); // the core exits when this pipe closes
        let deadline = Instant::now() + Duration::from_secs(8);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = child.try_wait() {
                return;
            }
            thread::sleep(Duration::from_millis(100));
        }
        let _ = child.kill();
    }
}

// --- commands for the web UI ---------------------------------------------------

#[tauri::command]
fn boot_status(shell: tauri::State<'_, Shell>) -> BootStatus {
    shell.status.lock().unwrap().clone()
}

#[tauri::command]
fn retry_boot(app: AppHandle) {
    stop_core(&app);
    boot(app);
}

#[tauri::command]
async fn pick_folder(app: AppHandle) -> Option<String> {
    app.dialog()
        .file()
        .blocking_pick_folder()
        .and_then(|p| p.into_path().ok())
        .map(|p| p.display().to_string())
}

#[tauri::command]
fn open_external(app: AppHandle, url: String) -> Result<(), String> {
    if !(url.starts_with("https://") || url.starts_with("http://")) {
        return Err("only web links can be opened".into());
    }
    app.opener().open_url(url, None::<&str>).map_err(|e| e.to_string())
}

#[tauri::command]
fn open_logs(app: AppHandle) -> Result<(), String> {
    let logs = data_dir().join("logs");
    let _ = fs::create_dir_all(&logs);
    app.opener()
        .open_path(logs.display().to_string(), None::<&str>)
        .map_err(|e| e.to_string())
}

/// `irisecho-app --runtime`: set up the core's environment if it is missing or
/// out of date, print its Python on stdout, and end. No window, so no display
/// is needed: this runs before anything of Tauri or GTK starts.
fn runtime_only(package: &tauri::PackageInfo) -> i32 {
    let status = Arc::new(Mutex::new(BootStatus { echo: true, ..Default::default() }));
    let result = tauri::utils::platform::resource_dir(package, &tauri::Env::default())
        .map(|dir| dir.join("resources"))
        .map_err(|e| format!("Could not find the app's resources: {e}"))
        .and_then(|res| ensure_runtime(&res, &status));
    match result {
        Ok(python) => {
            println!("{}", python.display());
            0
        }
        Err(e) => {
            eprintln!("{e}");
            1
        }
    }
}

/// WebKitGTK saves a download (an exported file) to the Downloads folder and
/// shows nothing: say where it went.
#[cfg(target_os = "linux")]
fn say_where_it_went<R: tauri::Runtime>(
    webview: tauri::Webview<R>,
    event: tauri::webview::DownloadEvent<'_>,
) -> bool {
    use tauri::webview::DownloadEvent;
    if let DownloadEvent::Finished { path, success, .. } = event {
        let text = match (success, path) {
            (true, Some(path)) => format!("Saved {}", path.display()),
            (true, None) => "Saved to the Downloads folder.".to_string(),
            (false, _) => "The download did not finish.".to_string(),
        };
        webview.app_handle().dialog().message(text).title("IrisEcho").show(|_| {});
    }
    true
}

fn main() {
    let context = tauri::generate_context!();
    if std::env::args().nth(1).as_deref() == Some(RUNTIME_ONLY) {
        std::process::exit(runtime_only(context.package_info()));
    }
    let mut builder = tauri::Builder::default();
    // A second launch brings the first one's window forward and ends. First
    // among the plugins, so nothing else of the second launch gets to run.
    // Not with IRISECHO_HOME: that is another IrisEcho with data of its own (a
    // build being tried beside the installed app), and the lock on the data
    // folder still keeps each folder to one core.
    if std::env::var_os("IRISECHO_HOME").is_none() {
        builder = builder.plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(win) = app.get_webview_window("main") {
                let _ = win.unminimize();
                let _ = win.show();
                let _ = win.set_focus();
            }
        }));
    }
    builder
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .manage(Shell::default())
        .invoke_handler(tauri::generate_handler![
            boot_status,
            retry_boot,
            pick_folder,
            open_external,
            open_logs
        ])
        .setup(|app| {
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("IrisEcho")
                .inner_size(1440.0, 920.0)
                .min_inner_size(1024.0, 680.0)
                .background_color(tauri::window::Color(14, 11, 22, 255))
                // Tauri's own handler takes every file dropped on the window and
                // reports it handled, so the page's drop zones never got the file.
                .disable_drag_drop_handler()
                // A file dropped outside a drop zone must not replace the app in
                // the window: there is no Back button to return from it.
                .on_navigation(|url| url.scheme() != "file");
            #[cfg(target_os = "linux")]
            let window = window.on_download(say_where_it_went);
            let window = window.build();
            match window {
                Ok(win) => {
                    *app.state::<Shell>().splash.lock().unwrap() = win.url().ok();
                    boot(app.handle().clone());
                }
                Err(e) => {
                    // No window to say it in, and an error returned from here is a silent end.
                    let handle = app.handle().clone();
                    app.dialog()
                        .message(format!(
                            "IrisEcho could not open its window.\n{e}\n\nLogs are in {}.",
                            data_dir().join("logs").display()
                        ))
                        .title("IrisEcho")
                        .kind(MessageDialogKind::Error)
                        .show(move |_| handle.exit(1));
                }
            }
            Ok(())
        })
        .build(context)
        .expect("IrisEcho could not start its window")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                stop_core(app);
            }
        });
}
