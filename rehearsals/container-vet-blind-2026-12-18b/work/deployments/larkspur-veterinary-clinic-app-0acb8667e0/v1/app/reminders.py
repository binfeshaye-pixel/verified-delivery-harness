from datetime import datetime, timedelta, timezone

from . import config
from .rules import parse_booking
from .util import clinic_tz, ids_in, parse_dt
from .util import field


def send_reminders(app, virtual_now):
    now = parse_dt(virtual_now) or datetime.now(timezone.utc)
    local = now.astimezone(clinic_tz())
    day = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = day + timedelta(days=1)
    label = day.date().isoformat()
    with app.store.named_lock("reminders:%s" % label):
        rec = app.store.get("reminders", label) or {"sent": [], "posted": False}
        if rec["posted"]:
            return {"status": "handled", "summary": "reminders for %s already done (%d)" % (label, len(rec["sent"]))}
        resp, err = app.call("bookings_list", {"start": day.isoformat(), "end": end.isoformat()})
        if err:
            return {"status": "handled", "summary": "could not list bookings: %s" % err}
        for bid, raw in ids_in(resp):
            if bid in rec["sent"] or not isinstance(raw, dict):
                continue
            b = parse_booking(raw)
            if b["status"] != "booked" or not b["client"]:
                continue
            d = parse_dt(b["starts_at"])
            when = d.astimezone(clinic_tz()).strftime("%I:%M %p").lstrip("0") if d else ""
            text = "Reminder: %s's %s is tomorrow at %s. %s" % (b["pet"], b["procedure"], when, config.SIGNATURE)
            _, e = app.call("messages_send", {"client": str(b["client"]), "text": text, "idempotency_key": "reminder:%s" % bid})
            if e:
                continue
            rec["sent"].append(bid)
            app.store.put("reminders", label, rec)
        n = len(rec["sent"])
        line = "Sent %d appointment reminder%s for tomorrow." % (n, "" if n == 1 else "s")
        _, e = app.call("teamchat_post", {"channel": config.REMINDER_CHANNEL, "text": line, "idempotency_key": "reminders-post:%s" % label})
        rec["posted"] = True
        app.store.put("reminders", label, rec)
        return {"status": "handled", "summary": "%s%s" % (line, " (post refused: %s)" % e if e else "")}
