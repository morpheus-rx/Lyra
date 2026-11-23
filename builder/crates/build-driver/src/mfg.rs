//! The optional Linux DLSS-G companion built beside the game.

use build_compile::{
    options::Settings,
    packages,
    toolchain::{self, Toolchain},
};
use build_core::report::Reporter;
use build_core::{Error, IoContext, Result, child};
use std::path::{Path, PathBuf};

/// Marker written beside the game when its companion is installed.
pub const MARK: &str = ".longshot_linux_dlssg_mfg";
/// Preloaded companion library beside the game.
pub const LIBRARY: &str = "liblongshot_dlssg_unlocker.so";

/// Compile the companion with the same toolchain and Vulkan headers as the renderer.
pub fn compile(root: &Path, work: &Path, settings: &Settings, r: &Reporter) -> Result<(PathBuf, PathBuf)> {
    if settings.windows {
        return Err(Error::player("mfg_linux_only", "Experimental DLSS MFG supports Linux builds only."));
    }
    let source = root.join("host/dlssg_unlocker.cpp");
    if !source.is_file() {
        return Err(Error::player(
            "mfg_source_missing",
            format!("The MFG companion source is missing: {}", source.display()),
        ));
    }
    let dirs = packages::cpm_dirs(settings, root, work);
    let headers = packages::header_package(&packages::VK_HEADERS[0], settings.header_dirs[0].as_deref(), &dirs)
        .ok_or_else(|| Error::player("mfg_vulkan_headers_missing", "Experimental DLSS MFG needs Vulkan headers."))?;
    let tc = Toolchain::find(settings, work, &|line| r.log(line))?;
    std::fs::create_dir_all(work).at(work)?;
    let library = work.join(LIBRARY);
    let marker = work.join(MARK);
    let mut cmd = toolchain::clang(&tc.cxx);
    cmd.args(&tc.cxx_mode).args(&tc.target);
    cmd.args(["-std=c++20", "-O2", "-fPIC", "-shared"]);
    cmd.arg(format!("-I{}", headers.join("include").display()));
    cmd.arg(&source).arg("-o").arg(&library).arg("-ldl");
    let output = child::output(&mut cmd).at(&tc.cxx)?;
    if !output.status.success() {
        return Err(Error::player(
            "mfg_companion_failed",
            format!("Experimental DLSS MFG companion did not compile: {}", String::from_utf8_lossy(&output.stderr)),
        ));
    }
    std::fs::write(&marker, []).at(&marker)?;
    r.log(format!("Experimental DLSS MFG: {}", library.display()));
    Ok((library, marker))
}
