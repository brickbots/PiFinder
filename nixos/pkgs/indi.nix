# INDI with the mount drivers PiFinder uses: core INDI (OnStep/OnStepX,
# LX200, SynScan, iOptron, Celestron, PMC-8, AM5 and more) and the 3rd-party
# mount drivers that core INDI does not have. No camera drivers.
# nixos/indi.nix installs it; the flake exports it as packages.<system>.indi,
# so the tests run the same INDI as the device.
{ pkgs }:
let
  inherit (pkgs) lib;

  # NixOS 26.11 has 2.2.5. In 2.2.6 most drivers report their mount type
  # (TELESCOPE_MOUNT_TYPE), and OnStepX takes custom tracking rates.
  # Remove this version when nixpkgs has 2.2.6 or later.
  version = "2.2.6.1";

  fetchIndi = repo: hash: pkgs.fetchFromGitHub {
    owner = "indilib";
    inherit repo hash;
    rev = "v${version}";
  };
  thirdPartySrc = fetchIndi "indi-3rdparty" "sha256-s76u6ZIrXCMajZQ49We6+wkS4dAnGhVos0qBPaDe7Zs=";

  # The INDI project runs its own tests for each release. They need a download
  # of googletest, which a Nix build cannot do.
  release = src: old: {
    inherit version src;
    doCheck = false;
    cmakeFlags = lib.filter (flag: !lib.hasPrefix "-DINDI_BUILD_" flag) old.cmakeFlags;
  };

  indilib = pkgs.indilib.overrideAttrs (
    release (fetchIndi "indi" "sha256-BWD6797ci0HXoNdCFD1IEe+L4cDJt0tA9GBYKdFzNVA=")
  );

  # nixpkgs gives a relative INDI_DATA_DIR. Then some drivers install their XML
  # file into the build directory, and the mount menu does not show them.
  mountDriver = package:
    ((package.override { inherit indilib; }).overrideAttrs (release thirdPartySrc)).overrideAttrs (old: {
      cmakeFlags = lib.filter (flag: !lib.hasPrefix "-DINDI_DATA_DIR=" flag) old.cmakeFlags
        ++ [ "-DINDI_DATA_DIR=${placeholder "out"}/share/indi" ];
      postInstallCheck = "ls $out/share/indi/*.xml";
    });

  # nixpkgs has no package for the Tyr driver. It builds like the AOK driver.
  indi-tyr = (mountDriver pkgs.indi-3rdparty.indi-aok).overrideAttrs (old: {
    pname = "indi-3rdparty-indi-tyr";
    sourceRoot = "${thirdPartySrc.name}/indi-tyr";
    buildInputs = old.buildInputs ++ [ pkgs.nlohmann_json ];
  });

  # INDI has no ServoCat driver. This one is in our tree.
  indi-servocat = pkgs.callPackage ./indi-servocat { inherit indilib; };
in
pkgs.indi-with-drivers.override {
  inherit indilib;
  extraDrivers = map mountDriver (with pkgs.indi-3rdparty; [
    indi-aok
    indi-avalon
    indi-avalonud
    indi-bresserexos2
    indi-celestronaux
    indi-eqmod
    indi-starbook
    indi-starbook-ten
  ]) ++ [ indi-tyr indi-servocat ];
}
