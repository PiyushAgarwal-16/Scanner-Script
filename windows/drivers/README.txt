# Optional Offline Driver Drop-in Folder

Proprietary scanner drivers (such as Ricoh PaperStream IP) cannot be
redistributed inside a public repository, so this folder is intentionally empty.

To build a fully offline Windows installer for your organization:

1. Download the official Windows driver installers you need:
   - Ricoh fi-8170: PaperStream IP (TWAIN x64) from
     https://www.pfu.ricoh.com/global/scanners/fisp/dl/
     (Choose fi-8000 Series -> fi-8170 -> Windows -> PaperStream IP (TWAIN x64).)
   - Other brands: download the matching TWAIN / full driver package from the
     vendor links listed in INSTRUCTIONS.md.
   - Optional: extracted INF driver folders (`.inf` + `.cat` + `.sys`/`.dll`) or
     extracted `.msi` + `.cab` files for silent deployment.
2. Copy those files (`.msi`, `.exe`, or extracted INF subfolders) into this
   `windows\drivers\` folder.
3. Run `build_windows.bat` on Windows with Inno Setup 6 installed.
   `windows\installer.iss` automatically bundles everything in this folder into
   `AnswerBookletScanner-Setup.exe`, and `windows\setup_drivers.ps1` will install
   them during setup:
   - `.inf` files -> silent `pnputil /add-driver ... /install`
   - `.msi` files -> silent `msiexec /i ... /qn /norestart`
   - `.exe` files -> launched interactively so the vendor license & wizard can run
