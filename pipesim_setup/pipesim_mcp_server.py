"""
PIPESIM MCP server for the NC8A wells (AGOCO).

Lets Claude (desktop app) read and run the PIPESIM model through the
PIPESIM Python Toolkit (sixgill).

Run modes
---------
  python pipesim_mcp_server.py                 -> starts the MCP server (stdio)
  python pipesim_mcp_server.py --export OUTDIR  -> dumps every well's inputs to
                                                  OUTDIR (JSON + Excel/CSV), no MCP

Model path comes from the PIPESIM_MODEL environment variable, or the default below.
"""

import json
import os
import sys
import datetime
import traceback

DEFAULT_MODEL = r"C:\Users\mohamed hassi\Desktop\hamada\V-25_NC8.pips"
MODEL_PATH = os.environ.get("PIPESIM_MODEL", DEFAULT_MODEL)

# Component types read for every well (names as used by the PIPESIM toolkit).
WELL_PARTS = [
    "Well", "Completion", "Tubing", "Casing", "RodPump", "ESP", "GasLiftInjection",
    "Choke", "Sink", "Source", "Packer", "Connection",
]

# --------------------------------------------------------------------------
# PIPESIM access
# --------------------------------------------------------------------------
_model = None


def _sixgill():
    from sixgill.pipesim import Model                      # noqa: F401
    from sixgill import definitions                        # noqa: F401
    return Model, definitions


def get_model():
    """Open the model once and keep it open."""
    global _model
    if _model is None:
        Model, d = _sixgill()
        units = getattr(getattr(d, "Units", None), "FIELD", None)
        _model = Model.open(MODEL_PATH, units=units) if units else Model.open(MODEL_PATH)
    return _model


def close_model(save=False):
    global _model
    if _model is not None:
        if save:
            _model.save()
        _model.close()
        _model = None


def _clean(v):
    """Make toolkit values JSON friendly."""
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if hasattr(v, "to_dict"):
        try:
            return _clean(v.to_dict())
        except Exception:
            pass
    return str(v)


def _find(component, filt="ALL"):
    """Names of all components of one type (empty list if the type is unknown)."""
    m = get_model()
    _, d = _sixgill()
    all_ = getattr(d, "ALL", filt)
    try:
        res = m.find(**{component: all_})
    except Exception:
        return []
    return list(res) if res else []


def _values(component, name):
    m = get_model()
    for call in (
        lambda: m.get_values(**{component: name}, show_units=True),
        lambda: m.get_values(context=name, show_units=True),
        lambda: m.get_values(**{component: name}),
        lambda: m.get_values(context=name),
    ):
        try:
            res = call()
            if res:
                # get_values returns {context: {param: value}}
                if isinstance(res, dict) and len(res) == 1 and isinstance(next(iter(res.values())), dict):
                    return _clean(next(iter(res.values())))
                return _clean(res)
        except Exception:
            continue
    return {"error": "could not read values"}


def _belongs(name, well):
    n = str(name)
    return n == well or n.startswith(well + ":") or n.startswith(well + " ")


def list_wells_impl():
    return sorted(str(w) for w in _find("Well"))


def well_data_impl(well):
    data = {"well": well, "model": MODEL_PATH, "read_at": datetime.datetime.now().isoformat(timespec="seconds")}
    for part in WELL_PARTS:
        names = [n for n in _find(part) if _belongs(n, well)] if part != "Well" else [well]
        if names:
            data[part] = {str(n): _values(part, n) for n in names}
    # Surface items (choke, sink) sit in the network, not inside the well context:
    # keep those that are named after the well's own numbering is not reliable,
    # so list every surface item once in export instead.
    return data


def surface_items_impl():
    out = {}
    for part in ("Choke", "Sink", "Source", "Connection"):
        names = _find(part)
        if names:
            out[part] = {str(n): _values(part, n) for n in names}
    return out


def run_nodal_impl(well, outlet_pressure_psia=None):
    m = get_model()
    _, d = _sixgill()
    task = m.tasks.nodalanalysis
    kwargs = {"producer": well}
    try:
        cond = task.get_conditions(producer=well)
    except Exception:
        cond = None
    if outlet_pressure_psia is not None and cond is not None:
        try:
            cond["OutletPressure"] = outlet_pressure_psia
            task.set_conditions(producer=well, conditions=cond)
        except Exception:
            pass
    sv = getattr(d, "SystemVariables", None)
    if sv is not None:
        wanted = [getattr(sv, n) for n in (
            "PRESSURE", "TEMPERATURE", "VOLUME_FLOWRATE_LIQUID_STOCKTANK",
            "VOLUME_FLOWRATE_OIL_STOCKTANK", "WATER_CUT_STOCKTANK", "GOR_STOCKTANK",
        ) if hasattr(sv, n)]
        if wanted:
            kwargs["system_variables"] = wanted
    results = task.run(**kwargs)
    out = {"well": well}
    for attr in ("system", "node", "summary", "messages"):
        if hasattr(results, attr):
            out[attr] = _clean(getattr(results, attr))
    return out


def export_all_impl(outdir):
    os.makedirs(outdir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    wells = list_wells_impl()
    data = {w: well_data_impl(w) for w in wells}
    data["_surface"] = surface_items_impl()
    jpath = os.path.join(outdir, f"NC8A_model_inputs_{stamp}.json")
    with open(jpath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

    # Flat table: one row per well / component / parameter
    rows = []
    for w, wd in data.items():
        if w == "_surface":
            for part, items in wd.items():
                for name, params in items.items():
                    for p, v in (params.items() if isinstance(params, dict) else [("value", params)]):
                        rows.append(["(surface)", part, name, p, json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v])
            continue
        for part, items in wd.items():
            if not isinstance(items, dict) or part in ("well", "model", "read_at"):
                continue
            for name, params in items.items():
                for p, v in (params.items() if isinstance(params, dict) else [("value", params)]):
                    rows.append([w, part, name, p, json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v])
    tpath = None
    try:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Model inputs"
        ws.append(["Well", "Component type", "Component", "Parameter", "Value"])
        for r in rows:
            ws.append(r)
        tpath = os.path.join(outdir, f"NC8A_model_inputs_{stamp}.xlsx")
        wb.save(tpath)
    except Exception:
        import csv
        tpath = os.path.join(outdir, f"NC8A_model_inputs_{stamp}.csv")
        with open(tpath, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f).writerows([["Well", "Component type", "Component", "Parameter", "Value"]] + rows)
    return {"wells": wells, "json": jpath, "table": tpath, "rows": len(rows)}


# --------------------------------------------------------------------------
# MCP server
# --------------------------------------------------------------------------
def build_server():
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP("pipesim-nc8a")

    def safe(fn, *a, **k):
        try:
            return json.dumps(fn(*a, **k), indent=2, ensure_ascii=False)
        except Exception as e:
            return json.dumps({"error": str(e), "trace": traceback.format_exc(limit=3)})

    @mcp.tool()
    def model_info() -> str:
        """Path of the PIPESIM model and the wells it holds."""
        return safe(lambda: {"model": MODEL_PATH, "wells": list_wells_impl()})

    @mcp.tool()
    def list_wells() -> str:
        """List every well in the PIPESIM model."""
        return safe(list_wells_impl)

    @mcp.tool()
    def get_well_data(well: str) -> str:
        """All entered inputs for one well: completion (Pr, PI, IPR, fluid, WC, GOR),
        tubing, casing, rod pump and other downhole equipment."""
        return safe(well_data_impl, well)

    @mcp.tool()
    def get_surface_equipment() -> str:
        """Chokes, sinks (separators) and connections in the model, with their settings."""
        return safe(surface_items_impl)

    @mcp.tool()
    def export_all_data(output_folder: str = r"C:\Users\mohamed hassi\Desktop\hamada\export") -> str:
        """Export every well's entered inputs to JSON and Excel in the given folder."""
        return safe(export_all_impl, output_folder)

    @mcp.tool()
    def run_nodal(well: str, outlet_pressure_psia: float | None = None) -> str:
        """Run Nodal analysis for one well and return the operating point."""
        return safe(run_nodal_impl, well, outlet_pressure_psia)

    @mcp.tool()
    def set_parameter(component_type: str, component: str, parameter: str, value: str, save: bool = False) -> str:
        """Change one input (e.g. component_type='Completion', parameter='ReservoirPressure').
        Only saves the .pips file when save=True. Ask the engineer before saving."""
        def _set():
            m = get_model()
            try:
                v = float(value)
            except ValueError:
                v = value
            m.set_value(**{component_type: component}, parameter=parameter, value=v)
            if save:
                m.save()
            return {"set": [component, parameter, v], "saved": save}
        return safe(_set)

    @mcp.tool()
    def reload_model() -> str:
        """Close and reopen the model (use after editing it in the PIPESIM window). Does not save."""
        return safe(lambda: (close_model(save=False), {"reopened": list_wells_impl()})[1])

    return mcp


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--export":
        outdir = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(MODEL_PATH), "export")
        try:
            print(json.dumps(export_all_impl(outdir), indent=2, ensure_ascii=False))
        finally:
            close_model(save=False)
    else:
        build_server().run()
