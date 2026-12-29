// SPDX-License-Identifier: Apache-2.0
fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    #[cfg(feature = "blood")]
    build_blood();
}

#[cfg(feature = "blood")]
fn build_blood() {
    use std::{env, path::PathBuf, process::Command};

    println!("cargo:rerun-if-changed=blood");
    println!("cargo:rerun-if-env-changed=BLOOD_CC");
    println!("cargo:rerun-if-env-changed=BLOOD_CPU");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let lib = format!("{}zarya_blood{}", env::consts::DLL_PREFIX, env::consts::DLL_SUFFIX);
    let status = Command::new("blood")
        .current_dir("blood")
        .args(["build", "zarya", "--offline", "--emit", "cdylib"])
        .arg("-o")
        .arg(out.join(lib))
        .status()
        .expect("Install Blood 0.0.26 to build the blood feature");
    assert!(status.success(), "Blood build failed with {status}");
    println!("cargo:rustc-link-search=native={}", out.display());
    println!("cargo:rustc-link-lib=dylib=zarya_blood");
}
