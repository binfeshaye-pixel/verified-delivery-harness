"""Thin helpers around world.call: unwrap envelopes, classify outages."""

OUTAGE_MARKERS = ("503", "temporarily", "timeout", "service_unavailable")


def is_outage(text):
    t = str(text).lower()
    return any(m in t for m in OUTAGE_MARKERS)


def unwrap(r):
    if not isinstance(r, dict):
        return r
    if isinstance(r.get("data"), dict) and ("ok" in r or "status" in r["data"] or "response" in r["data"]):
        if r.get("ok") is False and r.get("error"):
            return {"error": str(r["error"])}
        return _inner(r["data"])
    if "response" in r and "status" in r:
        return _inner(r)
    if r.get("ok") is False and r.get("error"):
        return {"error": str(r["error"])}
    return r


def _inner(d):
    resp = d.get("response", d)
    if not isinstance(resp, dict):
        return resp
    if d.get("status") == "error" and not resp.get("error"):
        resp = dict(resp, error=d.get("error") or "error")
    return resp


class Refused(Exception):
    pass


def call(world, tool, args):
    """Return the unwrapped answer. Outages raise (re-sent later); other exceptions become {'error':...}."""
    try:
        raw = world.call(tool, args)
    except Exception as e:  # noqa: BLE001
        if is_outage(e):
            raise
        return {"error": str(e) or e.__class__.__name__}
    res = unwrap(raw)
    if isinstance(res, dict) and res.get("error") and is_outage(res.get("error")):
        raise RuntimeError("503 service_unavailable from %s" % tool)
    return res


def write(world, tool, args):
    """Write call; a business refusal raises Refused."""
    res = call(world, tool, args)
    if isinstance(res, dict) and res.get("error"):
        raise Refused("%s: %s" % (tool, res.get("error")))
    return res
