# libcamera with the Python bindings for picamera2. The device
# (nixos/python-env.nix) and the dev shell (flake.nix) use this overlay.
final: prev: {
  libcamera = (prev.libcamera.override {
    # PiFinder uses Python 3.13; the default of NixOS 26.11 is 3.14.
    python3 = final.python313;
    python3Packages = final.python313Packages;
    # The Pi uses its hardware ISP.
    withSoftispGPU = false;
  }).overrideAttrs (old: {
    # NixOS 26.11 has 0.8.0. The optical black patch and the camera tests on
    # a PiFinder are for 0.7.2. Move both together.
    version = "0.7.2";
    src = final.fetchgit {
      url = "https://git.libcamera.org/libcamera/libcamera.git";
      rev = "v0.7.2";
      hash = "sha256-vhFkeT1j2KKm+CVvGrtH5BEYJSEdaX7N7DRdA0a9EWk=";
    };
    patches = (old.patches or []) ++ [
      ./patches/libcamera-imx290-optical-black.patch
    ];
    # picamera2 uses the Python bindings. The GStreamer plugin has no user
    # and brings audio and video libraries to the device.
    mesonFlags = (old.mesonFlags or []) ++ [ "-Dgstreamer=disabled" ];
    buildInputs = builtins.filter
      (input: !(builtins.elem input (with final.gst_all_1; [ gstreamer gst-plugins-base ])))
      (old.buildInputs or []);
  });
}
