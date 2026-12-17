{
  buildPythonPackage,
  buildNpmPackage,
  importNpmLock,
  lib,
  pythonOlder,
  pytestCheckHook,
  fastapi,
  httpx,
  pillow,
  pydantic,
  uvicorn,
  setuptools,
}:
let
  frontend = buildNpmPackage {
    name = "steersman-frontend";
    src = ./frontend;
    npmDeps = importNpmLock { npmRoot = ./frontend; };
    inherit (importNpmLock) npmConfigHook;
    installPhase = "cp -r dist $out";
  };
in
buildPythonPackage {
  name = "steersman";
  src = lib.cleanSource ./.;
  pyproject = true;
  disabled = pythonOlder "3.12";

  preBuild = "cp -r ${frontend} steersman/static";

  nativeBuildInputs = [ setuptools ];

  propagatedBuildInputs = [
    fastapi
    httpx
    pillow
    pydantic
    uvicorn
  ];

  # Isolate the CLI before Python fixup adds the packaged dependency paths.
  postInstall = ''
    sed -i '1s/$/ -I/' "$out/bin/steersman"
  '';

  nativeCheckInputs = [
    pytestCheckHook
  ];

  # Skip integration tests during build (they launch the installed CLI)
  disabledTestMarks = [ "integration" ];

  meta = {
    mainProgram = "steersman";
  };
}
