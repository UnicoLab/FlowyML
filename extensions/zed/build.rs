fn main() {
    println!("cargo:rerun-if-changed=extension.toml");
    let manifest = std::fs::read_to_string("extension.toml").expect("extension manifest");
    let version = manifest
        .lines()
        .find_map(|line| line.strip_prefix("version = "))
        .expect("extension version")
        .trim_matches('"');
    println!("cargo:rustc-env=FLOWYML_STUDIO_VERSION={version}");
}
