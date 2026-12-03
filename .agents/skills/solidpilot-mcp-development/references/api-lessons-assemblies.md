# SolidWorks API lessons: assemblies, components, mates, saving, large models

## Inserting and addressing components

- **Inserting components**: `x/y/z` place the part's bounding-box centre; pass an identity
  `transform_json` to put the part origin on the assembly origin. A `.sldasm` is preloaded as an
  assembly (`OpenDoc6` with `swDocASSEMBLY`), so sub-assemblies insert too. Mates referencing
  deleted geometry show as errors in "What's Wrong": delete them and fix the component
  (`place_component`).
- **A configuration passed at insertion does not stick by itself**: the instance comes in on
  the file's active configuration. `insert_component(config=...)` checks the name against
  `GetConfigurationNames` first, sets `ReferencedConfiguration` after the insert, rebuilds and
  reads it back (`applied_configuration`).
- **File paths**: `AddComponent5` returned null for a forward-slash path (`C:/dir/part.sldprt`)
  of a part that was not loaded; normalize with `Path.GetFullPath`.
- **Nested components**: `add_mate`, `analyze_assembly(faces|edges)` and `place_component` accept
  a component inside a sub-assembly by its instance path from the active assembly
  (`Sub-1/Part-1`, as `components_flat` and `check_rebuild` print it), so a top-level mate can tie
  parts of two different sub-assemblies.
- **Instance paths**: `IComponent2.Name2` of a nested component carries its parent path. Find
  `A-1/B-1` by walking down `GetComponents(true)` / `GetChildren()` comparing the last segment.
  Building `ComponentPath` for all ~1000 components took ~15 s per lookup.
- **Compare components by their chain of `GetID()` values, not by name**: a sub-assembly's own
  tree can name the same instance differently from the top (seen after Pack and Go).
- **Moving a sub-assembly up the tree**: read its world transform (`components_flat` of a part it
  contains at identity), delete it from the old parent (its mates go with it), insert it into the
  new parent with that `transform_json`, then mate it; `check_rebuild` every assembly touched.
- **Deleting components**: `IComponent2.Select4(append, null, false)` for each, then
  `IModelDocExtension.DeleteSelection2(0)`; works on suppressed components, deletes their mates,
  removes them from every configuration. Only components of the active assembly itself (a nested
  one belongs to its sub-assembly document).
- **Replacing**: `ReplaceComponents2` re-attaches mates only to matching geometry, so a
  re-imported model breaks them; `IPartDoc.InsertPart3` (solids 1, break link 512) adds bodies to
  the existing file instead, and hidden sheet bodies keep carrying mates. A replaced instance is
  renamed after the new file (and may be renumbered).

## Face indices and imports

- **Face indices differ between a multi-body part and its component**: `analyze_model(faces)` on
  the part and `analyze_assembly(faces, component)` enumerate bodies in different orders when a
  part has several bodies (an imported board with its connector models), so an index read on the
  part document selects another face in the assembly. Always take mate indices from
  `analyze_assembly(faces, component=...)` and identify the face there by normal, area and point
  (component-local coordinates). Single-body parts number their faces the same in both.
- **STEP imports**: a multi-body STEP opens as an assembly; saving it to a `.sldprt` path makes a
  part, but the open document stays the import. `import_step` saves, closes the import
  (`CloseDoc`) and opens the saved part (`OpenDoc6`). Face queries on large imports (thousands of
  faces) take minutes: run them once and reuse the indices.
- **Exit faces**: terminal tips and ribs often stand a fraction of a mm proud of a connector's
  rear face. Pick the largest planar face within ~1 mm of the outermost one along the exit
  direction, not the outermost face.

## Mates

- **Add-mate errors**: `AddMate5` returns a mate even when it reports an error through its
  out-parameter (swAddMateError_e: 1 no error, 5 over-defined assembly, ...), and an accepted mate
  can still turn other mates into errors. `add_mate` diffs `GetWhatsWrong` before and after and
  deletes the new mate (select its feature, `DeleteSelection2`) on any problem. A second set of
  mates on a rigid sub-assembly already located by mates over-defines it even when the geometry
  agrees exactly. What's Wrong and `GetErrorCode2` both give code 1 for such a mate.
- **Mates of a component**: `IComponent2.GetMates()` returned nothing for nested and lightweight
  components; walk the `MateGroup` sub-features (mate folders included) of the active assembly
  and test each `IMate2.MateEntity(k).ReferenceComponent`.
- A FIXED component of a multi-configuration sub-assembly keeps one position per configuration:
  a move made in one configuration reverted when another configuration rebuilt. Set it in every
  configuration that shows it, then read each back.

- **Seating on a stud** (`seat_on_stud`): pair each candidate contact face with the lug face
  that looks at it. One shared "up" direction for every candidate picked a face on the wrong side
  of the lug.

## Lightweight, suppression, configurations

- **Component references are stored per configuration** (`IComponent2.ComponentReference`, what
  a from-to import matches) of the assembly that holds the connectors. In a configuration
  without them `routing_status` finds no connector, and the route's wires lose their segment
  paths in memory (cut lengths stay, `segments_count` 0) until the document is reloaded. Read and
  edit a route only in a configuration where its connectors carry their references.
- **Run `routing_status(route=...)` from the assembly that holds the route**: from an assembly
  above it, wire ends match every component with that reference in the whole tree (hundreds of
  false `detached` stubs).
- **A suppressed component keeps the file path of its last load**: after a Pack and Go,
  suppressed parts still pointed into the ORIGINAL folder while `file_dependencies` (search
  rules) resolved them to the copy, so unsuppressing would load the original. Delete unused
  placeholders instead of leaving them suppressed.

- **Lightweight components**: `IComponent2.IsSuppressed()` returned true for a lightweight part:
  read suppression with `GetSuppression2` only. A lightweight component has no bodies
  (`GetBodies3` empty, `GetModelDoc2` often null); `SetSuppression2(3)` resolves it and the other
  instances of its file, and can rename instances, so re-find components by `GetID` chain
  afterwards (`ResolveForGeometry`). Open an assembly lightweight or resolved with
  `GetOpenDocSpec`, `LightWeight`, `UseLightWeightDefault = false`, `OpenDoc7`;
  `GetLightWeightComponentCount` / `ResolveAllLightWeightComponents(false)` for the whole tree.
- **Component state**: `IComponent2.GetSuppression2` / `SetSuppression2`
  (swComponentSuppressionState_e: 0 suppressed, 1 lightweight, 2 fully resolved, 3 resolved;
  SetSuppression2 returns swSuppressionError_e, 2 = ok), `Visible` (0 / 1),
  `ReferencedConfiguration`; all act on the active configuration of the assembly that holds the
  component. Resolving one nested component resolves its sub-assembly, not its siblings.
- **Configurations**: `AddConfiguration3(name, comment, alt, options)` copies the active one
  (option 128 = don't activate); `ShowConfiguration2` returns false for the configuration that is
  already active; a component inserted in one configuration appears in all of them unless the
  others have `SuppressNewComponentModels`.
- **Lightweight configuration switches**: switching lightweight nested components directly to
  another configuration (`ReferencedConfiguration`) in a large assembly can fail to apply the
  configuration on the first pass and let mates against still-lightweight neighbours drift.
  Resolve all lightweight components first (`check_rebuild(resolve_lightweight=True)`).

## Large assemblies and surface models

- Per-component COM loops over a 1000-component assembly (mates of every match, or faces of a
  9000-face part) run for many minutes: name components, and stop the execution server to abort a
  read-only call.
- Save-as-part geometry is the user preference `swSaveAssemblyAsPartOptions` (201;
  `swSaveAsmAsPartOptions_e` 1 all components, 2 exterior components, 3 exterior faces). An
  "exterior components" save keeps every face of each visible component (9,418 faces against ~840
  for the "exterior faces" skin of the same model: the view lags), and FeatureWorks offers
  feature recognition when the user opens it (answer No). Its bodies are one `BaseBody` feature
  each, so internal bodies can be deleted or suppressed one by one (`analyze_model('bodies')`
  gives each body's box and lists the sheet bodies, which show which components are visible).
- Suppression is per configuration, but body visibility (`IBody2.HideBody`) is shared by all
  configurations. Deleting features does not shrink the file on a plain save, and a second
  configuration adds to it.

## Saving

- `IModelDoc2.Save3` of an assembly does not write its modified references (route
  sub-assemblies, connector parts after a routing import, components rebuilt or resolved by
  checks); on an unmodified document it still rewrites the file. `save_document` therefore saves
  the modified open documents among the assembly's components first (`ISldWorks.GetDocuments` +
  `GetSaveFlag`, parts before assemblies, only under `reference_root`, virtual `\VC~~\` documents
  skipped), skips unmodified documents unless `force`, and reports `unsaved_open_documents`.
- Paths matching a fragment of the env variable `SOLIDPILOT_READONLY_PATHS` (inherited from the
  adapter, and sent by it with every request; `/` normalised to `\`) are refused, by every tool
  that writes a file (`save_document`, `close_document(save)`, `import_step`,
  `save_body_as_part`, `export_document`, `batch_export`, `flatten_route`, `route_drawing`).
- **Replacing**: compare paths normalised (`Path.GetFullPath`); a replaced instance is renamed
  after the new file, so find it by component ID, name or old transform. **Nested deletes**:
  open the parent sub-assembly (the `NESTED_COMPONENT` error names it) and delete there.
