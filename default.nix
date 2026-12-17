{
  buildPythonPackage,
  buildNpmPackage,
  importNpmLock,
  lib,
  pythonOlder,
  pytestCheckHook,
  fastapi,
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

  # Skip integration tests during build (they require the installed executable)
  disabledTestMarks = [ "integration" ];

  # pythonImportsCheck = [ "steersman" ];

  meta = {
    mainProgram = "steersman";
    # description = "A short description of my application";
    # homepage = "https://github.com";
    # license = lib.licenses.mit;
  };
}
