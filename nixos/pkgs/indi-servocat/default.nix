# INDI driver for the StellarCAT ServoCat. INDI has no driver for it.
{ stdenv, pkg-config, indilib, libnova }:
stdenv.mkDerivation {
  pname = "indi-servocat";
  version = "0.1";
  src = ./.;
  nativeBuildInputs = [ pkg-config ];
  buildInputs = [ indilib libnova ];
  buildPhase = ''
    runHook preBuild
    $CXX -std=c++17 -O2 -Wall -Wextra -Werror servocat.cpp -o indi_servocat_telescope \
      $(pkg-config --cflags libindi) -lindidriver -lnova
    runHook postBuild
  '';
  installPhase = ''
    runHook preInstall
    install -D -t $out/bin indi_servocat_telescope
    install -D -m644 -t $out/share/indi indi_servocat.xml
    runHook postInstall
  '';
}
