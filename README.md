# Resize

Resize geometry by rewriting a captured dimension. Select two edges, two
faces or two groups, capture the distance between them, then type a new
target value: the geometry stretches or moves to match it, in one undo
step.

<img width="1344" height="756" alt="resize" src="https://github.com/user-attachments/assets/9658f713-91a8-4a43-9bdd-21268f4c862e" />



## Install

Copy `resize.py` into one IngeTrazo plugins folder only, for example the
per-user folder.

## Modes

The Mode list opens in this order:

1. **Selected lines** - select a first set of edges and click Capture 1st selected lines, then select a second set of edges and click Capture 2nd selected lines. Rewriting the target moves the driven set's vertices along the axis; the faces sharing those vertices stretch with it.

2. **Edge stretch** - select two edges. Rewriting the target moves the driven edge vertices along the axis; the faces sharing those vertices stretch with it.

3. **Face stretch** - select two faces. Rewriting the target moves the driven face vertices along the axis; the side faces stretch with it.

4. **Group distance** - select two groups. Rewriting the target moves the driven group without deforming it.

Edges and faces may belong to a group or to loose geometry. Two edges or
faces that share a vertex are refused at capture time, because stretching
one would move the other.

## Capture dimension

The panel has two separate sections. **Capture dimension** holds the
fields used only to capture a new dimension:

- **Mode** - Edge stretch, Face stretch or Group distance.
- **Name** - the name stored with the dimension.
- **Axis** - Auto, X, Y or Z. Auto is the world axis with the largest
  separation between the two centres, never the diagonal between them, so
  rewriting the target cannot drift sideways between axes. The measured
  value is the separation projected on that one axis, and the move is
  strictly along it, with no lateral component. Choosing Selected line
  in the Axis field lets you define a custom 3D measurement and movement
  direction directly from the viewport.
- **Anchor** - First selection, Centre or Second selection, in that
  order. Selection order is preserved: the measured value is the signed
  distance from the first selected centre to the second, so selecting the
  right-hand face first measures negative.
  - **First selection** keeps the first selection fixed and moves the
    second by the whole delta.
  - **Centre** keeps the midpoint between the two centres fixed and moves
    each side by half the delta, in opposite directions.
  - **Second selection** keeps the second selection fixed and moves the
    first by minus the delta.

Select the two objects in the order you mean, then click
**Capture dimension**. The status line names the first and second
selections and the measured value.

## Rewrite target

**Rewrite target** holds the dimension list, the selected dimension, its
measured value and an independent **Target** field. Capturing a dimension,
a host refresh and selecting a list row never overwrite a typed target,
and Apply always uses the selected (or last captured) dimension exactly
as captured, with the target exactly as typed.

Type the new value - a comma or a dot both work as the decimal separator -
and click **Apply target**. A target larger than the measured value
stretches or separates; a smaller target shrinks or closes. The status
line reports the delta, the measured value before and after, and the route
that executed. One Ctrl+Z undoes the whole move.

- **Update measured** re-reads the distance after you moved the objects by
  hand. It never moves anything.
- **Delete** removes the selected dimension from the list.

## How the move executes

Edge stretch and Face stretch run the native
`MoveVerticesCommand(positions, delta)` command, with the driven edge or
face vertex positions and the shift along the axis, so the viewport
regenerates exactly as it does for a native move. Group distance runs the
native `MoveGroupCommand`. Centre anchor runs both sides inside one
compound command, still one undo step. If a native command or the history
is unavailable, the plugin falls back to a snapshot mutation, then to a
direct vertex mutation, and the status line names the route used; undo may
not include a direct fallback move. After a loose-geometry stretch only a
minimal safe refresh runs; viewport caches are never cleared.

## Saved dimensions

Captured dimensions are saved in the current file, in
`scene.plugin_data["resize"]` - save the file to persist them. They are
never stored program-wide. Dimensions saved under the former Driving
Dimensions name are read and migrated to `resize` on the next save.
Groups are remembered by uid when the host exposes one, otherwise by name.
There are no settings tools: the dimension list itself is the file data.

Note: moving a component moves all its copies.

## License

GPL-3.0-or-later. Copyright (C) 2026 Arthur and contributors.
