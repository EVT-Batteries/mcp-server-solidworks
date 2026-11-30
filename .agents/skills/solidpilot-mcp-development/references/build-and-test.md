# Building and testing

## Looking up SolidWorks APIs

Look up every SolidWorks API in the installed interop assembly before writing code (names and
overloads that look plausible often do not exist):

```powershell
$sw = [Reflection.Assembly]::LoadFrom("C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\api\redist\SolidWorks.Interop.sldworks.dll")
$sw.GetType("SolidWorks.Interop.sldworks.ISketchManager").GetMembers() | Where-Object Name -match "3D|Spline" | ForEach-Object { "$_" }
$c = [Reflection.Assembly]::LoadFrom("C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\api\redist\SolidWorks.Interop.swconst.dll")
[int][Enum]::Parse($c.GetType("SolidWorks.Interop.swconst.swFeatureNameID_e"), "swFmSweep")
```

Use swconst enum values as inlined `int` constants (`(int)swX_e.swY` casts are fine; never a
swconst type at runtime: that DLL is not shipped in `bin/Debug`). API help files:
`api\sldworksapi.chm` and `api\routingapi.chm`; decompile with
`hh.exe -decompile <outdir> <file>.chm` run from a folder without spaces.

## Building

```powershell
$msb = "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\MSBuild\Current\Bin\MSBuild.exe"
$sln = "<fork>\execution\solidworks\SolidworksExecution.sln"
& $msb $sln /t:Restore /p:RestorePackagesConfig=true          # once per clone (packages/ is ignored)
& $msb $sln /t:Build /p:Configuration=Debug /p:OutDir=<scratch dir>\   # compile check, server keeps running
Get-Process SolidworksExecution -ErrorAction SilentlyContinue | Stop-Process   # it locks its exe
& $msb $sln /t:Build /p:Configuration=Debug                     # into bin/Debug
```

- MSBuild ships with Visual Studio Build Tools; building needs the .NET Framework 4.8 targeting
  pack. The commands run from any directory.
- New or changed tools appear only after an MCP restart (the adapter does not hot-reload).
- After stopping the server it is down: call `ensure_ready` (or any MCP tool) before direct HTTP
  calls.
- `bin/Debug` is tracked in git despite `.gitignore`: commit the rebuilt `.exe` / `.pdb` with the
  source change (a rebuild may also refresh `SolidWorks.Interop.sldworks.dll` from the local
  SolidWorks install).
- Python tests (contract, HTTP client, error-passing, plan and corridor tests), from `adapters/`:
  `uv run --with pytest --with-requirements claude/requirements.txt --with-editable ../compiler/solidworks python -m pytest claude/tests -q`
- Format only the files you change: `adapters/claude/server.py` is not ruff-formatted, so running
  `ruff format` on it rewrites thousands of lines.
- Inside the C# server, `Environment` is ambiguous with `SolidWorks.Interop.sldworks.Environment`:
  write `System.Environment`.

## Testing before the MCP is restarted

Call the execution server directly. Fetch the version first, and do not name the helper `sp`
(a built-in PowerShell alias) or print with `Write-Output` inside it (that ends up in the return
value):

```powershell
function SwCall([string]$tool, [hashtable]$params = @{}) {
  $sv = (Invoke-RestMethod http://localhost:5000/api/tool/state).stateVersion
  $body = @{ operationId = [guid]::NewGuid().ToString(); tool = $tool; stateVersion = $sv; params = $params } | ConvertTo-Json -Depth 10
  $r = Invoke-RestMethod -Uri http://localhost:5000/api/tool/execute -Method Post -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
  if ($r.status -ne "COMPLETED") { Write-Host "!! $tool $($r.status): $($r.error.code) $($r.error.message)" }
  $r
}
```

Results are in `$r.cadState.features` (often one JSON string).

- **A new parameter**: the running adapter drops parameters it does not know without an error
  (the call succeeds without them). Call the execution server directly (`SwCall`) until the MCP
  is restarted.
- **Adapter-side code** can be run before the restart too: import `server` from `adapters/claude`
  in a Python process (same requirements), set `server._state_version = server.get_state()` and
  call `server._TOOL_FUNCS[name](**kwargs)`.
- **COM from a script**: PowerShell 7 has no `Marshal.GetActiveObject`, and late-bound calls on
  SolidWorks fail (`TYPE_E_ELEMENTNOTFOUND`). For a quick API experiment, compile a small C#
  class with `Add-Type` in Windows PowerShell 5.1 (`powershell.exe -STA`), loading
  `SolidWorks.Interop.sldworks.dll` from the SolidWorks install first (`Assembly.LoadFrom` before
  `Add-Type -ReferencedAssemblies`, or the type fails to load; warnings are errors). Routing
  interfaces (`IWire`, `IElectricalRoute`, `swWireRouteError_e`,
  `swSetRoutePathForWireErrorType_e`) are in `SolidWorks.Interop.SWRoutingLib.dll`.
- **COM from Python** (pywin32), for an edit no tool covers yet: bind the instance through its
  `SolidWorks_PID_<pid>` ROT entry (`GetActiveObject` can return a stale, closed instance; see
  `architecture.md`), and use early-bound wrappers from
  `win32com.client.gencache.EnsureModule` of the SldWorks type library: late binding fails on
  returned objects. Sketch points move with `EditSketch`, `ISketchPoint.SetCoords`,
  `InsertSketch2`.

## Testing safely

- Test new geometry tools on a **new unsaved part** (`open_new_part`, then
  `close_document(save=False)`), or on local copies. Never save over shared or released CAD;
  check the active document's title before `save_document`.
- **Verify numerically, not just "COMPLETED"**: read back what SolidWorks built. A swept tube's
  volume must equal pi*r^2*L for its measured path length; a polyline route's solved length must
  equal the length computed from its points (`create_3d_path` reports both); compare
  `measure_curves` / `analyze_model` before and after an edit.
- `screenshot(view=..., caption=...)` and read the PNG to inspect the result.
- After any structural change in an assembly (deleted features, moved, replaced or removed
  components) run `check_rebuild` on the top assembly: it reports every rebuild error and warning
  in every loaded sub-assembly and part, and for a broken mate the components it references. Fix,
  re-check, and only then save. Mates of a deleted component are deleted with it; mates whose
  geometry changed stay behind as errors (code 48 "broken") and must be deleted or re-made.
- A closed referenced document stays in memory: `CloseDoc` on a part that an open assembly
  references keeps the part with its unsaved changes; reopening it shows them, and saving the
  assembly would write them. To discard test changes, close the assembly without saving too.
- Saving a large top assembly writes rebuild-only changes into many references, even with
  `save_document(documents=[...])`. Close everything without saving afterwards, restore those
  files from version control, and reopen to confirm a clean rebuild.
- Temporary geometry in an assembly (`check_path_clearance`): `NewDocument(part template)`,
  build, `SaveAs3` to `%TEMP%`; activate the assembly, `AddComponent5`, set `Transform2` to the
  identity (x/y/z only centre the bounding box); check, then `Select4` +
  `Extension.DeleteSelection2(0)` and `CloseDoc`. The file stays locked until SOLIDWORKS releases
  the model (delete leftovers on the next call), and the assembly stays marked modified. Probe
  sweep rules (`Merge = false`, `max_paths` 24): `api-lessons-geometry.md`.
