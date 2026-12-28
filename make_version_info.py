"""Writes version_info.txt for PyInstaller, so musicz.exe shows its name, version and maker in
Properties > Details (antivirus programs trust programs with this info a bit more).
build_exe.bat runs this before building; the version comes from installer.py."""
import installer

nums = [int(x) for x in installer.VERSION.split(".")] + [0, 0, 0]
v = tuple(nums[:4])
dotted = ".".join(str(x) for x in v)
text = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(filevers={v}, prodvers={v}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0,
                    date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', '{installer.PUBLISHER}'),
      StringStruct('FileDescription', 'musicz - music library app'),
      StringStruct('FileVersion', '{dotted}'),
      StringStruct('InternalName', 'musicz'),
      StringStruct('LegalCopyright', '(c) {installer.PUBLISHER}'),
      StringStruct('OriginalFilename', 'musicz.exe'),
      StringStruct('ProductName', 'musicz'),
      StringStruct('ProductVersion', '{dotted}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
with open("version_info.txt", "w", encoding="utf-8") as f:
    f.write(text)
print(f"version_info.txt written for musicz {dotted}")
