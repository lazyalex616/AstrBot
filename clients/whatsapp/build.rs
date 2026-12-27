use std::{env, path::PathBuf, process::Command};

fn main() {
    println!("cargo:rerun-if-changed=app.ico");
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows")
        || env::var_os("CARGO_FEATURE_DESKTOP").is_none()
    {
        return;
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let rc = out.join("app.rc");
    std::fs::write(&rc, "1 ICON \"app.ico\"\n").unwrap();
    let msvc = env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc");
    let object = out.join(if msvc { "app.res" } else { "app.o" });
    let status = if msvc {
        Command::new("rc.exe")
            .arg("/nologo")
            .arg("/fo")
            .arg(&object)
            .arg(rc)
            .status()
    } else {
        let name = if cfg!(windows) {
            "windres".to_owned()
        } else {
            format!(
                "{}-w64-mingw32-windres",
                env::var("CARGO_CFG_TARGET_ARCH").unwrap()
            )
        };
        Command::new(name)
            .arg(rc)
            .args(["-O", "coff", "-o"])
            .arg(&object)
            .status()
    };
    match status {
        Ok(s) if s.success() => println!("cargo:rustc-link-arg={}", object.display()),
        _ => println!(
            "cargo:warning=Cannot embed the Windows icon. Build in a Windows SDK developer shell or with MinGW windres."
        ),
    }
}
