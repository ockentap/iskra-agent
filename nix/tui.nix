# Self-contained Iskra TUI, compiled by the same recipe as pnpm.
{ iskraNpmLib, ... }:
iskraNpmLib.buildPnpmPackage {
  dirs = [
    "ui-tui"
    "apps/shared"
    "scripts/build/tui.mjs"
    "scripts/build/freshness.mjs"
    "scripts/build/frontend-common.mjs"
  ];

  doCheck = false;

  buildPhase = ''
    runHook preBuild
    node scripts/build/tui.mjs --source "$PWD" --out "$TMPDIR/tui-product"
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib/iskra-tui
    cp -r "$TMPDIR/tui-product/." $out/lib/iskra-tui/
    runHook postInstall
  '';
}
