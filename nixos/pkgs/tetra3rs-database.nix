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

    # The Cedar database is for 10 to 30 degrees. The usual camera has 10.4
    # degrees, and fewer frames solve so close to the limit. This database
    # starts at 8.8 degrees, the lower end of the FOV gate for that camera.
    tetra3rs.SolverDatabase.generate_from_gaia(
        min_fov_deg=8.8, max_fov_deg=30.0
    ).save_to_file(sys.argv[1])
    PY
  '';
in
prev.tetra3rs.overrideAttrs (old: {
  postInstall = (old.postInstall or "") + ''
    ln -s ${database} $out/${site}/tetra3rs/pifinder-database.bin
  '';
})
