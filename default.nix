{
  buildPythonPackage,
  buildNpmPackage,
  fetchurl,
  python,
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
  starlette,
}:
let
  wheel = fetchurl {
    url = "https://files.pythonhosted.org/packages/c7/53/db155dafba82a2c87d4d3b6a3150fa7e3f8e3f5e51e4035ff922970e1e4e/comfy_cli-1.32.0-py3-none-any.whl";
    hash = "sha256-CTpgEIBLqZc3WqYdDwYnczWDfJH9lgQWx1ezD9iOaYY=";
  };
  conversion = buildPythonPackage {
    pname = "steersman-comfy-conversion";
    version = "1.32.0";
    src = ./converter;
    pyproject = true;
    nativeBuildInputs = [ setuptools ];
    postPatch = "${python.interpreter} unpack.py ${wheel}";
    pythonImportsCheck = [
      "comfy_cli.workflow_to_api"
      "comfy_cli.cql.engine"
    ];
    meta.license = lib.licenses.gpl3Only;
  };

  frontend = buildNpmPackage {
    name = "steersman-frontend";
    src = ./frontend;
    npmDeps = importNpmLock { npmRoot = ./frontend; };
    inherit (importNpmLock) npmConfigHook;
    installPhase = "cp -r dist $out";
    meta.license = lib.licenses.agpl3Only;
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
    conversion
    fastapi
    httpx
    pillow
    pydantic
    starlette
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
    license = lib.licenses.agpl3Only;
  };
}
