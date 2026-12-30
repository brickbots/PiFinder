# The PiFinder Python code for the VM tests that use NetworkManager.
{ pkgs, lib }:
rec {
  python = pkgs.python313.withPackages (ps: with ps; [
    dbus-python
    pygobject3
    python-pam
    pytz
  ]);
  pythonSource = lib.fileset.toSource {
    root = ../../../python;
    fileset = lib.fileset.fileFilter (file: file.hasExt "py") ../../../python/PiFinder;
  };
  # utils.py checks that the repository root has an astro_data folder.
  source = pkgs.runCommand "pifinder-test-source" { } ''
    mkdir -p $out/astro_data
    cp -r ${pythonSource} $out/python
  '';
  typelibs = import ../../pkgs/nm-typelibs.nix { inherit pkgs; };
  # Runs Python code with "net", the Network of the device.
  with-network = pkgs.writeShellScriptBin "with-network" ''
    export PYTHONPATH=${source}/python
    export GI_TYPELIB_PATH=${typelibs}
    exec ${python}/bin/python -c "from PiFinder import sys_utils; net = sys_utils.Network(); $1"
  '';
}
