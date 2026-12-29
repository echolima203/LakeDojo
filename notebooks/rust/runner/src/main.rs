//! Runs the Rust cells of one notebook, with evcxr.
//!
//! Each line on stdin is a request: {"code": "..."} runs a cell, and {"stop": true} ends the
//! one that is running. The answers go to stdout, one line of JSON per event, in the same form
//! that server.py uses for Python. The cell itself runs in a process of its own, started by
//! evcxr, so it never sees this stdin or stdout.

use std::collections::HashMap;
use std::io::{BufRead, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::Duration;

use evcxr::{CommandContext, Error, EvalCallbacks, Theme};
use serde_json::{Value, json};

const TABLE: &str = "application/vnd.lakedojo.table+json";

fn send(event: Value) {
    let mut out = std::io::stdout().lock();
    // When the server is gone, there is nobody left to run for.
    if writeln!(out, "{event}").and_then(|()| out.flush()).is_err() {
        std::process::exit(0);
    }
}

fn send_error(text: impl AsRef<str>) {
    send(json!({"type": "error", "text": text.as_ref().trim_end()}));
}

/// The best form of a result that the page can show.
fn show(content: HashMap<String, String>) {
    if let Some(table) = content.get(TABLE).and_then(|t| serde_json::from_str::<Value>(t).ok()) {
        let mut event = table;
        event["type"] = json!("table");
        send(event);
    } else if let Some(image) = content.get("image/svg+xml") {
        send(json!({"type": "image", "svg": image}));
    } else if let Some(image) = content.get("image/png") {
        send(json!({"type": "image", "data": image.replace('\n', "")}));
    } else if let Some(text) = content.get("text/markdown") {
        send(json!({"type": "markdown", "text": text}));
    } else if let Some(text) = content.get("text/plain") {
        if text != "()" {
            send(json!({"type": "text", "text": format!("{text}\n")}));
        }
    }
}

fn show_error(error: Error, code: &str) {
    let errors = match error {
        Error::CompilationErrors(errors) => errors,
        Error::SubprocessTerminated(_) => {
            return send_error(
                "Rust stopped by itself, most likely because it ran out of memory. \
                 Its variables are gone. Run the cells again from the top.",
            );
        }
        other => return send_error(other.to_string()),
    };
    for error in errors {
        let name = "cell".to_owned();
        let mut text = Vec::new();
        if let Some(report) = error.build_report(name.clone(), code.to_owned(), Theme::Light) {
            let _ = report.write(ariadne::sources([(name, code)]), &mut text);
        }
        if text.is_empty() {
            send_error(format!("{}\n{}", error.message(), error.help().join("\n")));
        } else {
            send_error(String::from_utf8_lossy(&text));
        }
    }
}

fn main() {
    // SAFETY: nothing else runs yet. A panic in a cell should show its message, not our own code.
    unsafe { std::env::set_var("RUST_BACKTRACE", "0") };
    // The process that runs the cells, and the one that wraps the compiler, end here.
    evcxr::runtime_hook();

    let started = CommandContext::new().and_then(|(mut context, outputs)| {
        context.execute(":load_config --quiet")?;
        Ok((context, outputs))
    });
    let (mut context, outputs) = match started {
        Ok(started) => started,
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    };
    let cell = context.process_handle();
    let running = Arc::new(Mutex::new(false));
    let stopped = Arc::new(AtomicBool::new(false));

    // What stopped the cell: the message of a panic, or the error of a `?`. Evcxr goes on after both.
    let problem = Arc::new(Mutex::new(None::<String>));
    let printed = [(outputs.stdout, false), (outputs.stderr, true)].map(|(lines, has_errors)| {
        let (copy, problem) = (lines.clone(), problem.clone());
        thread::spawn(move || {
            for line in lines {
                if !has_errors {
                    send(json!({"type": "text", "text": format!("{line}\n")}));
                    continue;
                }
                let mut problem = problem.lock().unwrap();
                if line == "LAKEDOJO_ERROR" || line.starts_with("thread '") && line.contains(" panicked at ") {
                    problem.get_or_insert_default();
                } else if line.starts_with("note: run with `RUST_BACKTRACE") {
                } else if let Some(problem) = problem.as_mut() {
                    *problem += &line;
                    *problem += "\n";
                } else {
                    send(json!({"type": "text", "text": format!("{line}\n")}));
                }
            }
        });
        copy
    });

    if std::env::args().nth(1).as_deref() == Some("--build") {
        // Compiles the crates while the image is built, so that cells find them ready.
        for line in ["1 + 1", "lakedojo::Table::new().with(\"a\", [1])"] {
            if let Err(error) = context.execute(line) {
                show_error(error, line);
                std::process::exit(1);
            }
        }
        return;
    }

    let (requests, waiting) = mpsc::channel::<String>();
    {
        let (running, stopped) = (running.clone(), stopped.clone());
        thread::spawn(move || {
            for line in std::io::stdin().lock().lines().map_while(Result::ok) {
                let Ok(request) = serde_json::from_str::<Value>(&line) else { continue };
                if request["stop"] == true {
                    // Compiling can't be stopped from here. The cell then ends before it runs.
                    let running = running.lock().unwrap();
                    if *running {
                        stopped.store(true, Ordering::SeqCst);
                        let _ = cell.lock().unwrap().kill();
                    }
                } else if let Some(code) = request["code"].as_str() {
                    let _ = requests.send(code.to_owned());
                }
            }
            std::process::exit(0);
        });
    }

    send(json!({"type": "ready"}));
    for code in waiting {
        stopped.store(false, Ordering::SeqCst);
        *problem.lock().unwrap() = None;
        *running.lock().unwrap() = true;
        let mut callbacks = EvalCallbacks { display: Some(&show), ..Default::default() };
        let result = context.execute_with_callbacks(&code, &mut callbacks);
        *running.lock().unwrap() = false;
        // Let the last lines that were printed go out first.
        while printed.iter().any(|lines| !lines.is_empty()) {
            thread::sleep(Duration::from_millis(1));
        }
        thread::sleep(Duration::from_millis(5));
        let problem = problem.lock().unwrap().take();
        let end = match result {
            Ok(_) if let Some(problem) = problem => {
                send_error(if problem.trim().is_empty() { "The cell stopped with an error." } else { &problem });
                json!({"type": "end", "status": "failed"})
            }
            Ok(output) => {
                show(output.content_by_mime_type);
                json!({"type": "end", "status": "done"})
            }
            Err(_) if stopped.load(Ordering::SeqCst) => {
                json!({"type": "end", "status": "stopped", "restarted": true})
            }
            Err(error) => {
                show_error(error, &code);
                json!({"type": "end", "status": "failed"})
            }
        };
        send(end);
    }
}
