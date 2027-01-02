{ pkgs, python ? pkgs.python313 }:
let
  inherit (pkgs) lib;

  # Stable astro data — catalogs, star patterns, ephemeris (~193MB, rarely changes)
  # hip_main.dat is now committed to astro_data/ upstream, so cp -r picks it up.
  astro-data = pkgs.stdenv.mkDerivation {
    pname = "pifinder-astro-data";
    version = "1.0";
    src = ../../astro_data;
    phases = [ "installPhase" ];
    installPhase = ''
      mkdir -p $out
      cp -r $src/* $out/
    '';
  };

  # The DB catalogs as numpy columns, built from astro-data (see
  # catalog-arrays.nix). Own derivation + symlink like astro-data.
  catalog-arrays = import ./catalog-arrays.nix { inherit pkgs python astro-data; };

  # UI fonts — ~31MB, effectively never change. Own derivation + symlink so they
  # are distributed once and not rewritten on every code change.
  fonts = pkgs.stdenv.mkDerivation {
    pname = "pifinder-fonts";
    version = "1.0";
    src = ../../fonts;
    phases = [ "installPhase" ];
    installPhase = ''
      mkdir -p $out
      cp -r $src/* $out/
    '';
  };

  # Only the files that the app reads at runtime go to the device. The other
  # root files (docs, plans, nix files, Raspbian scripts, hardware files)
  # stay out. A new root file or directory that the app reads must be added
  # here. python/tests/test_pifinder_src.py compares this list with the paths
  # that the app reads below utils.pifinder_dir.
  runtimeFiles = lib.fileset.unions [
    ../../python
    ../../default_config.json
    ../../markers
    ../../images/welcome.png
    ../../test_images
    ../../sky_sim
    ../../LICENSE
  ];

  # Development environments and caches can also live below python/.  In
  # particular, python/.venv is hundreds of MiB and must never become part
  # of the runtime source closure.
  devFiles = lib.fileset.unions (map lib.fileset.maybeMissing [
    ../../python/.venv
    ../../python/.mypy_cache
    ../../python/.pytest_cache
    ../../python/.ruff_cache
  ] ++ [
    # The build makes the .mo files. Those of a checkout can be too old.
    (lib.fileset.fileFilter (file: file.hasExt "mo") ../../python/locale)
  ]);

in
pkgs.stdenv.mkDerivation {
  pname = "pifinder-src";
  version = "0.0.1";
  src = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.difference runtimeFiles devFiles;
  };

  nativeBuildInputs = [ (python.withPackages (ps: [ ps.babel ])) ];
  phases = [ "installPhase" ];

  installPhase = ''
    mkdir -p $out
    cp -r --no-preserve=mode $src/* $out/
    find $out/python -type d -name __pycache__ -prune -exec rm -rf {} +

    # Bulky, stable inputs live in their own derivations and are symlinked in,
    # so a code change rewrites only the (small) code path — not astro-data
    # (~193MB) or fonts (~31MB). See ADR 0037.
    ln -s ${astro-data} $out/astro_data
    ln -s ${catalog-arrays} $out/catalog_arrays
    ln -s ${fonts} $out/fonts

    chmod -R u+w $out/python

    # gettext reads the compiled translations (.mo)
    PYTHONPATH=$out/python PYTHONDONTWRITEBYTECODE=1 \
      python3 -m PiFinder.compile_translations $out/python/locale

    # Pre-compile .pyc bytecode so Python skips compilation at runtime
    python3 -m compileall -q $out/python
  '';
}
