"""Write the Windows version resource PyInstaller embeds in the exe."""
import re
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
version = re.search(r'__version__ = "([^"]+)"', (root / "smart_sorter" / "__init__.py").read_text(encoding="utf-8")).group(1)
parts = [int(part) for part in version.split(".")] + [0] * (4 - len(version.split(".")))
numbers = ", ".join(str(part) for part in parts[:4])
target = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "build" / "version_info.txt"
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({numbers}), prodvers=({numbers}), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Smart File Organizer'),
      StringStruct('FileDescription', 'Smart File Organizer'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'SmartFileOrganizer'),
      StringStruct('LegalCopyright', 'MIT License'),
      StringStruct('OriginalFilename', 'SmartFileOrganizer.exe'),
      StringStruct('ProductName', 'Smart File Organizer'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding="utf-8")
print(version)
