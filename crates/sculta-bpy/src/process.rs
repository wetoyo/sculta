//! The Python child process and its channel: JSON lines, and binary frames of mesh commands.

use sculta_lang::LangError;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::time::{Duration, Instant};

const DEFAULT_TIMEOUT_SECS: u64 = 300;
const EXIT_TIMEOUT: Duration = Duration::from_secs(2);
const READY_TIMEOUT: Duration = Duration::from_secs(20);

/// Reads the first stdin line, then runs the embedded loader it carries. `sys.path` loses its
/// current-directory entry first, so a stray `json.py` next to the caller is never imported.
const BOOTSTRAP: &str = "import sys\n\
sys.path[:]=[p for p in sys.path if p]\n\
import json\n\
m=json.loads(sys.stdin.buffer.readline())\n\
exec(compile(m['modules'][0][1],'<sculta>/_sculta.py','exec'),{'__name__':'_sculta_boot','M':m})";

const MODULES: &[(&str, &str)] = &[
    ("_sculta", include_str!("../python/_sculta.py")),
    ("mathutils", include_str!("../python/mathutils.py")),
    ("bmesh", include_str!("../python/bmesh.py")),
    (
        "_sculta_search",
        include_str!("../python/_sculta_search.py"),
    ),
    (
        "_sculta_modifiers",
        include_str!("../python/_sculta_modifiers.py"),
    ),
    ("bpy", include_str!("../python/bpy.py")),
    ("_sculta_ops", include_str!("../python/_sculta_ops.py")),
];

/// Messages waiting for the kernel before Python has to wait.
const BACKLOG: usize = 64;

enum Message {
    Line(String),
    Mesh { stream: Vec<u8>, asks: bool },
}

/// What the script wants next.
pub enum Request {
    Json(Value),
    /// Commands for the mesh store; with `asks` Python waits for [`Python::answer`].
    Mesh {
        stream: Vec<u8>,
        asks: bool,
    },
}

/// A frame is `C` (commands) or `Q` (ending in a question), a length and the bytes. Anything else is a line.
fn read_message(input: &mut impl BufRead) -> std::io::Result<Option<Message>> {
    let kind = match input.fill_buf()?.first() {
        None => return Ok(None),
        Some(&b) => b,
    };
    if kind != b'C' && kind != b'Q' {
        let mut line = String::new();
        input.read_line(&mut line)?;
        return Ok(Some(Message::Line(line)));
    }
    let mut head = [0; 5];
    input.read_exact(&mut head)?;
    let len = u32::from_le_bytes([head[1], head[2], head[3], head[4]]);
    let mut stream = Vec::new();
    input.take(u64::from(len)).read_to_end(&mut stream)?;
    Ok(Some(Message::Mesh {
        stream,
        asks: kind == b'Q',
    }))
}

pub struct Python {
    child: Child,
    stdin: ChildStdin,
    messages: Receiver<Message>,
    deadline: Instant,
    timeout: Duration,
}

impl Drop for Python {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// `SCULTA_PYTHON`, or the usual names. Windows puts a Microsoft Store stub on PATH as `python3`, so
/// there the plain name is tried first; a stub never answers the handshake and is skipped.
fn candidates() -> Vec<Vec<String>> {
    let split = |s: &str| s.split(' ').map(String::from).collect::<Vec<_>>();
    match std::env::var("SCULTA_PYTHON") {
        Ok(p) if !p.trim().is_empty() => vec![vec![p.trim().to_string()]],
        _ if cfg!(windows) => ["python", "py -3", "python3"].map(split).to_vec(),
        _ => ["python3", "python"].map(split).to_vec(),
    }
}

impl Python {
    pub fn start(job: &Value) -> Result<Self, LangError> {
        let mut init = job.clone();
        // A list, because later modules import earlier ones.
        init["modules"] = json!(MODULES);
        let timeout = std::env::var("SCULTA_BPY_TIMEOUT_SECS")
            .ok()
            .and_then(|v| v.trim().parse().ok())
            .filter(|s| (1..=86_400).contains(s))
            .unwrap_or(DEFAULT_TIMEOUT_SECS);
        let mut tried = Vec::new();
        for cmd in candidates() {
            match Self::try_start(&cmd, &init, Duration::from_secs(timeout)) {
                Ok(py) => return Ok(py),
                Err(e) => tried.push(format!("{}: {e}", cmd.join(" "))),
            }
        }
        Err(LangError::Message(format!(
            "Blender Python scripts need Python 3.8+ (Blender itself is not needed). Install it or set \
             SCULTA_PYTHON=/path/to/python. Tried {}",
            tried.join("; ")
        )))
    }

    fn try_start(cmd: &[String], init: &Value, timeout: Duration) -> Result<Self, String> {
        let mut child = Command::new(&cmd[0])
            .args(&cmd[1..])
            .args(["-X", "utf8", "-c", BOOTSTRAP])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| e.to_string())?;
        let stdin = child.stdin.take().ok_or("no stdin")?;
        let stdout = child.stdout.take().ok_or("no stdout")?;
        let (tx, messages) = mpsc::sync_channel(BACKLOG);
        std::thread::spawn(move || {
            let mut input = BufReader::with_capacity(1 << 16, stdout);
            while let Ok(Some(message)) = read_message(&mut input) {
                if tx.send(message).is_err() {
                    break;
                }
            }
        });
        let mut py = Self {
            child,
            stdin,
            messages,
            deadline: Instant::now() + timeout,
            timeout,
        };
        py.write(init).map_err(|e| format!("did not start ({e})"))?;
        let ready = py
            .messages
            .recv_timeout(READY_TIMEOUT)
            .map_err(|_| "did not start".to_string())?;
        let Message::Line(ready) = ready else {
            return Err("unexpected output".into());
        };
        match serde_json::from_str::<Value>(&ready) {
            Ok(v) if v["op"] == "ready" => Ok(py),
            Ok(v) if v["op"] == "old" => Err(format!("version {} is too old", v["version"])),
            _ => Err("unexpected output".into()),
        }
    }

    fn write(&mut self, v: &Value) -> std::io::Result<()> {
        let mut line = v.to_string();
        line.push('\n');
        self.stdin.write_all(line.as_bytes())?;
        self.stdin.flush()
    }

    /// Let the script's own files flush before the process goes away.
    pub fn exit(mut self) {
        let end = Instant::now() + EXIT_TIMEOUT;
        while Instant::now() < end && matches!(self.child.try_wait(), Ok(None)) {
            std::thread::sleep(Duration::from_millis(2));
        }
    }

    pub fn reply(&mut self, v: &Value) -> Result<(), LangError> {
        self.write(v)
            .map_err(|e| LangError::Message(format!("bpy: Python stopped: {e}")))
    }

    /// Reply to a question about meshes: 1 or 0 for failure, a length and the bytes.
    pub fn answer(&mut self, answer: &Result<Vec<u8>, String>) -> Result<(), LangError> {
        let (ok, bytes) = match answer {
            Ok(b) => (1, b.as_slice()),
            Err(e) => (0, e.as_bytes()),
        };
        let mut head = vec![ok];
        head.extend((bytes.len() as u32).to_le_bytes());
        // One write for the usual small answer: Python wakes up once.
        let sent = if bytes.len() < 1 << 16 {
            head.extend(bytes);
            self.stdin.write_all(&head)
        } else {
            self.stdin
                .write_all(&head)
                .and_then(|()| self.stdin.write_all(bytes))
        };
        sent.and_then(|()| self.stdin.flush())
            .map_err(|e| LangError::Message(format!("bpy: Python stopped: {e}")))
    }

    pub fn next_request(&mut self) -> Result<Request, LangError> {
        let left = self.deadline.saturating_duration_since(Instant::now());
        let message = self.messages.recv_timeout(left).map_err(|e| {
            LangError::Message(match e {
                RecvTimeoutError::Timeout => format!(
                    "bpy: script stopped after {} s (raise SCULTA_BPY_TIMEOUT_SECS)",
                    self.timeout.as_secs()
                ),
                RecvTimeoutError::Disconnected => {
                    "bpy: Python exited before the script finished".into()
                }
            })
        })?;
        match message {
            Message::Mesh { stream, asks } => Ok(Request::Mesh { stream, asks }),
            Message::Line(line) => serde_json::from_str(&line)
                .map(Request::Json)
                .map_err(|e| LangError::Message(format!("bpy: bad reply: {e}"))),
        }
    }
}
