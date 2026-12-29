# Copyright 2026 Marimo. All rights reserved.

import marimo

__generated_with = "0.25.2"
app = marimo.App()


@app.cell
def _() -> tuple[object, marimo.ui.anywidget]:
    import anywidget
    import traitlets

    import marimo as mo

    class Paint(anywidget.AnyWidget):
        color = traitlets.Unicode("white").tag(sync=True)
        pixels = traitlets.Bytes(b"\x00").tag(sync=True)
        _esm = """
        export default {
          render({ model, el }) {
            const button = document.createElement("button");
            const log = document.createElement("span");
            function refresh() {
              button.textContent = model.get("color") + " " +
                model.get("pixels").getUint8(0);
            }
            model.on("change", refresh);
            model.on("msg:custom", (content, buffers) => {
              log.textContent += content + buffers[0].getUint8(0) + " ";
            });
            button.onclick = () => {
              for (const [color, value] of [["red", 1], ["blue", 2]]) {
                model.set("color", color);
                model.set("pixels", new DataView(Uint8Array.of(value).buffer));
                model.save_changes();
                model.send({ action: "draw" });
              }
            };
            refresh();
            el.append(button, log);
          }
        }
        """

    paint = Paint()

    def draw(widget, content, _buffers) -> None:
        if content["action"] == "draw":
            widget.send(widget.color, buffers=[widget.pixels])

    paint.on_msg(draw)
    wrapped = mo.ui.anywidget(paint)
    mo.hstack([paint, wrapped])
    return mo, wrapped


@app.cell
def _(mo, wrapped) -> None:
    mo.md(f"Python saw {wrapped.color} with pixel {wrapped.pixels[0]}")


if __name__ == "__main__":
    app.run()
