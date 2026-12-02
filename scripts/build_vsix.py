from __future__ import annotations

import json
import zipfile
from pathlib import Path


def build_vsix(repo_root: Path) -> Path:
    ext_dir = repo_root / "editors" / "vscode"
    pkg = json.loads((ext_dir / "package.json").read_text(encoding="utf-8"))
    version = pkg["version"]
    name = pkg["name"]
    publisher = pkg["publisher"]
    ext_kind_list = pkg.get("extensionKind") or ["ui"]
    ext_kind_val = ",".join(str(k) for k in ext_kind_list)

    dist_dir = repo_root / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    vsix_path = dist_dir / f"{name}-{version}.vsix"

    content_types = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="json" ContentType="application/json"/>\n'
        '  <Default Extension="js" ContentType="application/javascript"/>\n'
        '  <Default Extension="md" ContentType="text/markdown"/>\n'
        '  <Default Extension="svg" ContentType="image/svg+xml"/>\n'
        '  <Default Extension="txt" ContentType="text/plain"/>\n'
        '  <Default Extension="vsixmanifest" ContentType="text/xml"/>\n'
        '</Types>\n'
    )

    manifest = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">\n'
        '  <Metadata>\n'
        f'    <Identity Language="en-US" Id="{name}" Version="{version}" Publisher="{publisher}" />\n'
        f'    <DisplayName>{pkg["displayName"]}</DisplayName>\n'
        f'    <Description xml:space="preserve">{pkg["description"]}</Description>\n'
        '    <Tags>mcp,tts,accessibility,voice,player</Tags>\n'
        '    <Categories>Other</Categories>\n'
        '    <GalleryFlags>Public</GalleryFlags>\n'
        '    <Properties>\n'
        '      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="^1.80.0" />\n'
        '      <Property Id="Microsoft.VisualStudio.Code.ExtensionDependencies" Value="" />\n'
        '      <Property Id="Microsoft.VisualStudio.Code.ExtensionPack" Value="" />\n'
        f'      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="{ext_kind_val}" />\n'
        '    </Properties>\n'
        '  </Metadata>\n'
        '  <Installation>\n'
        '    <InstallationTarget Id="Microsoft.VisualStudio.Code"/>\n'
        '  </Installation>\n'
        '  <Dependencies/>\n'
        '  <Assets>\n'
        '    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" />\n'
        '    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true" />\n'
        '    <Asset Type="Microsoft.VisualStudio.Services.Content.License" Path="extension/LICENSE" Addressable="true" />\n'
        '  </Assets>\n'
        '</PackageManifest>\n'
    )

    with zipfile.ZipFile(vsix_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("extension.vsixmanifest", manifest)
        zf.writestr("extension/LICENSE", (repo_root / "LICENSE").read_text(encoding="utf-8"))
        for file_path in sorted(ext_dir.rglob("*")):
            if file_path.is_file():
                rel = file_path.relative_to(ext_dir).as_posix()
                zf.writestr(f"extension/{rel}", file_path.read_bytes())

    return vsix_path


if __name__ == "__main__":
    out = build_vsix(Path(__file__).resolve().parent.parent)
    print(out)
