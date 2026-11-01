"""
Run a fiducial calibration at every fiducial dot of the calibration target
(ex: both MR400 fiducials) instead of only where the stage is

Option OPTION (Calibration.multi_site, default Calibration.sites_default).
Only with the fiducial dot tracked and a target with saved dot positions.
Captures are tagged {"site": point}; the manifest params list the sites
"""

from uscope.cal import target as cal_target
from uscope.cal.analysis import track

OPTION = "all_sites"


def target_sites(store):
    """Fiducial dots of the selected target with a saved XY, in order"""
    name = cal_target.selected(store)
    t = cal_target.get_target(name)
    if t is None:
        return []
    positions = cal_target.positions(store, name)
    ret = []
    for point, label in t.points:
        if point not in t.diameters:
            continue
        pos = positions.get(point) or {}
        if pos.get("x") is None or pos.get("y") is None:
            continue
        ret.append({
            "target": name,
            "point": point,
            "label": label,
            "diameter_mm": t.diameters[point],
            "pos": dict(pos),
        })
    return ret


def label(store):
    """Checkbox label ("MR400 all"), None if the target has no dots"""
    t = cal_target.get_target(cal_target.selected(store))
    if t is None or not t.diameters:
        return None
    return "%s all" % t.title


def ctx_sites(ctx, cal):
    """Sites to measure at, None => only where the stage is"""
    if not cal.multi_site:
        return None
    if not ctx.option(cal.name, OPTION, cal.sites_default):
        return None
    if track.ctx_mode(ctx, cal.name) != track.FIDUCIAL:
        return None
    store = getattr(ctx.microscope, "cal_store", None)
    sites = target_sites(store) if store is not None else []
    if not sites:
        ctx.log("No saved calibration target fiducial positions (Fiducial "
                "check): measuring at the current position only")
        return None
    return sites


def visit(ctx, site):
    """Move to a site (backlash compensated), returns the position"""
    ctx.log("Moving to %s %s" % (site["target"], site["label"]))
    ctx.backlash_enable()
    ctx.move_absolute(dict(site["pos"]))
    ctx.wait_imaging_ok()
    return ctx.pos()


def each(ctx, ds, cal, collect_site):
    """
    Call collect_site(origin, match, progress) at each site, or once here
    match: capture tags to add ({} or {"site": point})
    progress(frac, text): this site's share of the progress bar
    """
    sites = ctx_sites(ctx, cal)
    if sites is None:
        collect_site(ctx.save_origin(), {}, ctx.progress)
        return
    ds.manifest["params"]["sites"] = [{
        k: site[k]
        for k in ("target", "point", "label", "diameter_mm")
    } for site in sites]
    ds.save_manifest()
    for i, site in enumerate(sites):
        ctx.check_running()
        origin = visit(ctx, site)

        def progress(frac, text, i=i, site=site):
            ctx.progress((i + frac) / len(sites),
                         "%s: %s" % (site["label"], text))

        collect_site(origin, {"site": site["point"]}, progress)


def ds_sites(ds):
    """
    [(site or None, capture match)] to analyze: one per site, or
    [(None, {})] for a single position run
    """
    sites = (ds.manifest.get("params") or {}).get("sites")
    if not sites:
        return [(None, {})]
    return [(site, {"site": site["point"]}) for site in sites]
