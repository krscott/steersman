set -eu
npm ci
wheel=$(mktemp)
trap 'rm -f "$wheel"' EXIT
curl -fsSL https://files.pythonhosted.org/packages/47/6f/afcfd212e34b6c5aa2399763e4bbc3558aa2f4dba35de86583c6c92fcfae/comfyui_frontend_package-1.62.3-py3-none-any.whl -o "$wheel"
echo "0f275b9b3bebee339c0b43f8f4faa1f97ec7d546370e91a08e5a4b4cc7826a4b  $wheel" | sha256sum -c -
python3 -m zipfile -e "$wheel" node_modules/.comfyui
