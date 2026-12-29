// SPDX-License-Identifier: Apache-2.0
fn main() {
    println!("cargo:rustc-check-cfg=cfg(zarya_host)");
    println!("cargo:rustc-check-cfg=cfg(zarya_portable)");
    println!("cargo:rerun-if-changed=build.rs");
    #[cfg(feature = "blood")]
    build_blood();
}

#[cfg(feature = "blood")]
fn build_blood() {
    use std::{env, path::PathBuf, process::Command};

    println!("cargo:rerun-if-changed=blood");
    for var in [
        "BLOOD_CC",
        "BLOOD_CPU",
        "BLOOD_STD_STORE",
        "ZARYA_BLOOD_COMPILER",
    ] {
        println!("cargo:rerun-if-env-changed={var}");
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let archive = cfg!(feature = "blood-static");
    let compiler = if archive {
        assert_eq!(
            env::var("TARGET").unwrap(),
            "x86_64-pc-windows-msvc",
            "blood-static requires the Windows x64 MSVC target"
        );
        let path =
            PathBuf::from(env::var_os("ZARYA_BLOOD_COMPILER").expect(
                "Set ZARYA_BLOOD_COMPILER to a Blood compiler with Windows staticlib support",
            ));
        assert!(
            path.is_absolute() && path.is_file(),
            "Expected a full path to the patched blood.exe"
        );
        println!("cargo:rerun-if-changed={}", path.display());
        path
    } else {
        PathBuf::from("blood")
    };
    let mut build = Command::new(compiler);
    build
        .current_dir("blood")
        .args(["build", "zarya", "--offline"]);
    if archive {
        // Keep the local compiler selected even if its version differs from the release pin.
        build
            .env("BLOOD_TOOLCHAIN", "local")
            .args(["--release", "--emit", "staticlib", "--lto", "off", "-o"])
            .arg(out.join("zarya_blood.lib"));
    } else {
        let lib = format!(
            "{}zarya_blood{}",
            env::consts::DLL_PREFIX,
            env::consts::DLL_SUFFIX
        );
        build.args(["--emit", "cdylib", "-o"]).arg(out.join(lib));
    }
    let status = build.status().expect("Could not run the Blood compiler");
    assert!(status.success(), "Blood build failed with {status}");
    println!("cargo:rustc-link-search=native={}", out.display());
    if archive {
        println!("cargo:rustc-link-lib=static=zarya_blood");
        for lib in [
            "kernel32",
            "synchronization",
            "bcrypt",
            "ws2_32",
            "legacy_stdio_definitions",
        ] {
            println!("cargo:rustc-link-lib={lib}");
        }
    } else {
        println!("cargo:rustc-link-lib=dylib=zarya_blood");
    }
}
