use std::{env, fs, path::PathBuf};

fn main() {
    println!("cargo:rerun-if-env-changed=TARNISHED_DIR");
    let loader = PathBuf::from(env::var_os("TARNISHED_DIR").expect("set TARNISHED_DIR"))
        .join("src/anim.rs").canonicalize().expect("cannot find Tarnished src/anim.rs");
    println!("cargo:rerun-if-changed={}", loader.display());
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("loader.rs");
    // Link the actual sandbox implementation, including its interpolation.
    fs::write(out, format!("#[path = {loader:?}] mod anim;\n")).unwrap();
}
