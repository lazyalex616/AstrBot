#![cfg_attr(all(windows, feature = "desktop"), windows_subsystem = "windows")]
mod content;
#[cfg(feature = "desktop")]
mod desktop;
mod engine;
mod store;

use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Read, Write},
    path::PathBuf,
    sync::Arc,
};
use tokio::sync::mpsc;

fn runtime() -> Result<tokio::runtime::Runtime> {
    Ok(tokio::runtime::Builder::new_multi_thread()
        .worker_threads(3)
        .enable_all()
        .build()?)
}

fn main() -> Result<()> {
    let mut headless = !cfg!(feature = "desktop");
    let mut dir = None;
    let mut profile = String::from("default");
    let mut offline = false;
    let mut args = std::env::args_os().skip(1);
    while let Some(arg) = args.next() {
        match arg.to_str() {
            Some("--headless") => headless = true,
            Some("--offline") => offline = true,
            Some("--data-dir") => {
                dir = Some(PathBuf::from(
                    args.next().context("Missing data directory")?,
                ))
            }
            Some("--profile") => {
                profile = args
                    .next()
                    .context("Missing profile name")?
                    .into_string()
                    .map_err(|_| anyhow::anyhow!("Invalid profile"))?;
                ensure!(
                    !profile.is_empty()
                        && profile.len() <= 64
                        && profile
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b)),
                    "Use a short profile name containing letters, digits, hyphens or underscores"
                );
            }
            Some("--help" | "-h") => {
                println!(
                    "astrweave-whatsapp [--headless] [--data-dir DIR | --profile NAME] [--offline]"
                );
                return Ok(());
            }
            _ => bail!("Unknown argument. See --help"),
        }
    }
    let dir = match dir {
        Some(path) => path,
        None => directories::ProjectDirs::from("org", "AstrWeave", "WhatsApp")
            .context("Cannot resolve profile directory")?
            .data_local_dir()
            .join(profile),
    };
    if !dir.exists() {
        let mut builder = std::fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder.recursive(true).create(&dir)?;
    }
    let dir = std::path::absolute(dir)?;
    if headless {
        let output: engine::Output = Arc::new(|event| {
            let mut out = io::stdout().lock();
            if serde_json::to_writer(&mut out, &event).is_ok() {
                let _ = out.write_all(b"\n").and_then(|_| out.flush());
            }
        });
        let (tx, rx) = mpsc::channel(64);
        let errors = output.clone();
        std::thread::spawn(move || {
            let mut input = io::stdin().lock();
            let mut buf = Vec::new();
            loop {
                buf.clear();
                let Ok(n) = Read::by_ref(&mut input)
                    .take(1024 * 1024)
                    .read_until(b'\n', &mut buf)
                else {
                    break;
                };
                if n == 0 {
                    break;
                }
                if n >= 1024 * 1024 && buf.last() != Some(&b'\n') {
                    errors(json!({"id":null,"ok":false,"error":"Exceeded request size limit"}));
                    if input.skip_until(b'\n').is_err() {
                        break;
                    }
                    continue;
                }
                match serde_json::from_slice::<Value>(&buf) {
                    Ok(value) => {
                        if tx.blocking_send(value).is_err() {
                            break;
                        }
                    }
                    Err(_) => errors(json!({"id":null,"ok":false,"error":"Invalid JSON"})),
                }
            }
        });
        if let Err(e) = runtime()?.block_on(Box::pin(engine::run(
            dir,
            rx,
            output.clone(),
            offline,
            std::future::pending(),
        ))) {
            output(json!({"event":"status","state":"error","error":e.to_string()}));
            return Err(e);
        }
        return Ok(());
    }
    #[cfg(feature = "desktop")]
    return desktop::show(dir, offline);
    #[cfg(not(feature = "desktop"))]
    bail!("Built without desktop support")
}
