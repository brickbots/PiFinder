# libcamera with the Python bindings for picamera2. The device
# (nixos/python-env.nix) and the dev shell (flake.nix) use this overlay.
final: prev: {
  libcamera = prev.libcamera.overrideAttrs (old: {
    # v0.7.2 binds Camera with pybind11's smart holder (upstream cb5fcd20).
    # With v0.7.0 and pybind11 3.0.4 (NixOS 26.05), CameraManager.cameras
    # fails with "Unable to convert std::shared_ptr<T> to Python", so
    # picamera2 finds no camera. Drop this when nixpkgs has >= 0.7.2.
    version = "0.7.2";
    src = final.fetchgit {
      url = "https://git.libcamera.org/libcamera/libcamera.git";
      rev = "v0.7.2";
      hash = "sha256-vhFkeT1j2KKm+CVvGrtH5BEYJSEdaX7N7DRdA0a9EWk=";
    };
    patches = (old.patches or []) ++ [
      ./patches/libcamera-imx290-optical-black.patch
    ];
    # 0.7.2 adds optional features the 0.7.0 recipe does not know, and the
    # recipe turns every auto feature on. Off: the cam tool outputs and the
    # GPU software ISP (the Pi uses its hardware ISP), and libdw backtraces.
    # The nixpkgs master recipe for 0.7.2 turns off the same cam outputs
    # and libdw.
    # picamera2 uses the Python bindings. The GStreamer plugin has no user
    # and brings audio and video libraries to the device.
    mesonFlags = (old.mesonFlags or []) ++ [
      "-Dpycamera=enabled"
      "-Dcam-jpeg=disabled"
      "-Dcam-output-sdl2=disabled"
      "-Dapps-output-dng=disabled"
      "-Dsoftisp-gpu=disabled"
      "-Dlibdw=disabled"
      "-Dgstreamer=disabled"
    ];
    buildInputs = builtins.filter
      (input: !(builtins.elem input (with final.gst_all_1; [ gstreamer gst-plugins-base ])))
      (old.buildInputs or []) ++ [
        final.python313
        final.python313.pkgs.pybind11
        final.libyuv
      ];
  });
}
