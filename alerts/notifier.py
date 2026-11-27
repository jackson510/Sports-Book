"""Discord webhook / email alerts for new +EV and arbitrage opportunities (off by default)."""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage

import requests

log = logging.getLogger(__name__)


class Notifier:
    name = "base"

    def send(self, subject: str, body: str) -> bool:  # pragma: no cover - interface
        raise NotImplementedError


class DiscordNotifier(Notifier):
    name = "discord"

    def __init__(self, webhook_url: str, session=None):
        self.url = webhook_url
        self.session = session or requests

    def send(self, subject: str, body: str) -> bool:
        content = f"**{subject}**\n{body}"
        ok = True
        # Discord limits messages to 2000 characters
        for i in range(0, len(content), 1900):
            try:
                r = self.session.post(self.url, json={"content": content[i:i + 1900]}, timeout=10)
                if r.status_code >= 300:
                    log.error("Discord webhook returned %s: %s", r.status_code, r.text[:200])
                    ok = False
            except requests.RequestException as exc:
                log.error("Discord webhook failed: %s", exc)
                ok = False
        return ok


class EmailNotifier(Notifier):
    name = "email"

    def __init__(self, host: str, port: int, user: str | None, password: str | None, sender: str,
                 recipients: list[str], use_tls: bool = True):
        self.host, self.port, self.user, self.password = host, port, user, password
        self.sender, self.recipients, self.use_tls = sender, recipients, use_tls

    def send(self, subject: str, body: str) -> bool:
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, self.sender, ", ".join(self.recipients)
        msg.set_content(body)
        try:
            with smtplib.SMTP(self.host, self.port, timeout=20) as smtp:
                if self.use_tls:
                    smtp.starttls()
                if self.user and self.password:
                    smtp.login(self.user, self.password)
                smtp.send_message(msg)
            return True
        except (smtplib.SMTPException, OSError) as exc:
            log.error("Email alert failed: %s", exc)
            return False


def build_notifiers(cfg: dict) -> list[Notifier]:
    a = cfg.get("alerts", {})
    if not a.get("enabled"):
        return []
    out: list[Notifier] = []
    if a.get("discord", {}).get("enabled"):
        url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        if url:
            out.append(DiscordNotifier(url))
        else:
            log.warning("Discord alerts enabled but DISCORD_WEBHOOK_URL is not set")
    if a.get("email", {}).get("enabled"):
        host = os.environ.get("SMTP_HOST", "").strip()
        to = [x.strip() for x in os.environ.get("ALERT_EMAIL_TO", "").split(",") if x.strip()]
        if host and to:
            out.append(EmailNotifier(
                host=host, port=int(os.environ.get("SMTP_PORT", "587")),
                user=os.environ.get("SMTP_USER") or None, password=os.environ.get("SMTP_PASSWORD") or None,
                sender=os.environ.get("ALERT_EMAIL_FROM") or os.environ.get("SMTP_USER") or "sportsbook@localhost",
                recipients=to, use_tls=os.environ.get("SMTP_STARTTLS", "true").lower() != "false"))
        else:
            log.warning("Email alerts enabled but SMTP_HOST / ALERT_EMAIL_TO are not set")
    return out


def format_opportunity(o: dict) -> str:
    d = o["details"]
    kick = d.get("kickoff")
    kick_txt = kick.strftime("%a %b %d %H:%M UTC") if hasattr(kick, "strftime") else str(kick)
    if o["kind"] == "ev":
        return (f"+EV {d['edge_pct']:.2f}% | {d['matchup']} ({kick_txt})\n"
                f"  {d['bet']} {d['price']} @ {d['book']} (fair {d['fair']} via {d['fair_source']}, "
                f"EV ${d['ev_per_100']:.2f}/$100)")
    mid = " [MIDDLE]" if d.get("is_middle") else ""
    return (f"ARB {d['profit_pct']:.2f}%{mid} | {d['matchup']} {d['market']} ({kick_txt})\n"
            f"  {d['summary']} (bankroll ${d['bankroll']:.0f})")


def compose(opps: list[dict]) -> tuple[str, str]:
    n_arb = sum(o["kind"] == "arb" for o in opps)
    n_ev = len(opps) - n_arb
    parts = []
    if n_arb:
        parts.append(f"{n_arb} arbitrage")
    if n_ev:
        parts.append(f"{n_ev} +EV")
    subject = "Sports-Book: " + " & ".join(parts) + " opportunit" + ("y" if len(opps) == 1 else "ies")
    ordered = sorted(opps, key=lambda o: (o["kind"] != "arb", -o["value"]))
    return subject, "\n\n".join(format_opportunity(o) for o in ordered)


def send_alerts(notifiers: list[Notifier], opps: list[dict]) -> bool:
    if not notifiers or not opps:
        return False
    subject, body = compose(opps)
    sent = False
    for n in notifiers:
        if n.send(subject, body):
            log.info("Sent %d alert(s) via %s", len(opps), n.name)
            sent = True
    return sent
