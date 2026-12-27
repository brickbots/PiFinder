# tetra3rs with its star database inside the package. A Pi needs many seconds
# to make the database, so the build makes it. The app reads it from the
# package (python/PiFinder/solver_choice.py), so a new tetra3rs or star catalog
# always comes with its own database.
{ pkgs, final, prev }:
let
  site = "lib/python3.13/site-packages";
  database = pkgs.runCommand "tetra3rs-database" {
    PYTHONPATH = pkgs.lib.concatMapStringsSep ":" (p: "${p}/${site}") [
      prev.tetra3rs
      final.gaia-catalog
      final.numpy
    ];
  } ''
    ${pkgs.python313}/bin/python - "$out" <<'PY'
    import sys
    import tetra3rs

    # The field range of the Cedar database: DB_MIN_FOV and DB_MAX_FOV.
    tetra3rs.SolverDatabase.generate_from_gaia(
        min_fov_deg=10.0, max_fov_deg=30.0
    ).save_to_file(sys.argv[1])
    PY
  '';
in
prev.tetra3rs.overrideAttrs (old: {
  postInstall = (old.postInstall or "") + ''
    ln -s ${database} $out/${site}/tetra3rs/pifinder-database.bin
  '';
})
