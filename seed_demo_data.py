#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from dotenv import load_dotenv
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from apps.db.control_base import ControlSessionLocal
from apps.db.control_models import GlobalUser, Tenant, TenantInvitation, TenantMembership
from apps.db.models import CallAudit, CallMetrics, ClassificationFlags, Transcription, TranscriptionEvents
from apps.db.tenant_manager import tenant_session_scope

load_dotenv()

MARKER = "DEMO_SEED_REMOVABLE_20260317"
EMAIL_DOMAIN = "weaudit.demo.local"
DEMO_PASSWORD = "Demo@12345"

POSITIVE_FLAGS = [1, 2, 3, 4, 6, 7, 8, 10, 12, 14, 15, 16, 17, 18, 22]
NEUTRAL_FLAGS = [1, 2, 3, 6, 7, 8, 10, 16, 18]
NEGATIVE_FLAGS = [5, 9, 11, 13, 19, 20, 21]


@dataclass(frozen=True)
class DemoUser:
    name: str
    email: str
    role: str


CHANNEL_AGENTS = {
    "call": ["Ananya Rao", "Karan Mehta", "Ritika Sen", "Dev Kapoor"],
    "chat": ["Aisha Khan", "Nikhil Bose", "Meera Das", "Rahul Jain"],
    "email": ["Priya Nair", "Arjun Shah", "Neha Verma", "Samar Ghosh"],
}

CALL_SCRIPT_TEMPLATES = [
    (
        "Billing escalation handled with empathy",
        "Customer called about an unexpected invoice increase and requested a breakdown of charges.",
        [
            ("SPEAKER_00", "Good afternoon, thank you for calling WeAudit support. My name is {agent}. How may I help you today?"),
            ("SPEAKER_01", "I am confused about this month's bill. It is much higher than usual."),
            ("SPEAKER_00", "I understand your concern. Let me review the account and explain the billing change clearly."),
            ("SPEAKER_01", "Please also confirm whether there are any late fees included."),
            ("SPEAKER_00", "I checked the ledger. There is a one-time plan upgrade, but no late fee was applied."),
        ],
    ),
    (
        "Retention save attempt for cancellation risk",
        "Caller wanted to cancel due to slow onboarding and asked for manager escalation.",
        [
            ("SPEAKER_00", "Hello, this is {agent} from customer care. I can help with your account concerns."),
            ("SPEAKER_01", "I am thinking of cancelling because setup is taking too long."),
            ("SPEAKER_00", "I am sorry for the delay. I can fast-track onboarding and raise this to our specialist desk today."),
            ("SPEAKER_01", "That would help, but I need a commitment on next steps."),
            ("SPEAKER_00", "Absolutely. I will send the timeline and ownership details before end of day."),
        ],
    ),
    (
        "Policy clarification for refund request",
        "Customer requested refund eligibility after partial feature usage during trial conversion.",
        [
            ("SPEAKER_00", "Thanks for contacting us. This is {agent}. Let me review the refund eligibility for your account."),
            ("SPEAKER_01", "I converted to the paid plan but want to know whether I still qualify for a refund."),
            ("SPEAKER_00", "I will check the activation timeline and trial-to-paid policy for you right now."),
            ("SPEAKER_01", "Please explain it in simple terms. I need to decide today."),
            ("SPEAKER_00", "Of course. I will summarize the policy and the exact refund window before we close the call."),
        ],
    ),
]

CHAT_SCRIPT_TEMPLATES = [
    (
        "Refund chatbot handoff",
        "Chat user asked for refund eligibility and agent provided a guided resolution path.",
        [
            ("SPEAKER_00", "Hi, welcome to support. I am {agent}."),
            ("SPEAKER_01", "I need help with a refund request for my latest order."),
            ("SPEAKER_00", "I can help. Please confirm the order number so I can review the status."),
            ("SPEAKER_01", "The order number is WR-20419 and it was delivered yesterday."),
            ("SPEAKER_00", "Thank you. I am checking the eligibility and will outline the next steps in a moment."),
        ],
    ),
    (
        "Plan upgrade question",
        "Chat session focused on enterprise pricing, feature access, and onboarding commitments.",
        [
            ("SPEAKER_00", "Hello, I am {agent}. What would you like to explore today?"),
            ("SPEAKER_01", "Can you explain what changes with the enterprise plan?"),
            ("SPEAKER_00", "Yes. It includes advanced analytics, role controls, and faster onboarding support."),
            ("SPEAKER_01", "Do we also get audit exports and team permissions?"),
            ("SPEAKER_00", "Yes, those are both included. I can also share an onboarding timeline."),
        ],
    ),
]

EMAIL_SCRIPT_TEMPLATES = [
    (
        "Quarterly renewal follow-up",
        "Customer asked for pricing confirmation and requested revised commercial terms by email.",
        "Subject: Renewal pricing and updated scope\nFrom: customer@example.com\nTo: support@weaudit.ai\n\nHello team,\nPlease share the updated commercial proposal for our quarterly renewal. We also need clarity on onboarding support and export access.",
    ),
    (
        "Service outage concern",
        "Customer reported an issue with delayed reports and asked for RCA plus SLA clarification.",
        "Subject: Report delivery delay and SLA question\nFrom: operations@example.com\nTo: support@weaudit.ai\n\nHi,\nOur team noticed a delay in report delivery this morning. Please provide an update, expected resolution, and SLA coverage details.",
    ),
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed removable demo data for WeAudit.")
    parser.add_argument("action", choices=["seed", "cleanup", "reseed", "status"], nargs="?", default="reseed")
    parser.add_argument("--tenant-id", type=int, default=int(os.getenv("TENANT_ID", "1")))
    return parser.parse_args()


def build_demo_users(tenant_slug: str) -> list[DemoUser]:
    return [
        DemoUser("Demo Admin", f"demo.admin+{tenant_slug}@{EMAIL_DOMAIN}", "admin"),
        DemoUser("Demo QA Lead", f"demo.qa+{tenant_slug}@{EMAIL_DOMAIN}", "admin"),
        DemoUser("Demo Analyst", f"demo.analyst+{tenant_slug}@{EMAIL_DOMAIN}", "viewer"),
        DemoUser("Demo Ops", f"demo.ops+{tenant_slug}@{EMAIL_DOMAIN}", "viewer"),
        DemoUser("Demo Coach", f"demo.coach+{tenant_slug}@{EMAIL_DOMAIN}", "viewer"),
    ]


def ensure_demo_users(tenant_id: int, tenant_slug: str) -> None:
    demo_users = build_demo_users(tenant_slug)
    with ControlSessionLocal() as session:
        for demo_user in demo_users:
            user = session.query(GlobalUser).filter_by(email=demo_user.email).first()
            if not user:
                user = GlobalUser(name=demo_user.name, email=demo_user.email, is_active=True)
                user.set_password(DEMO_PASSWORD)
                session.add(user)
                session.flush()

            membership = session.query(TenantMembership).filter_by(tenant_id=tenant_id, user_id=user.id).first()
            if not membership:
                membership = TenantMembership(
                    tenant_id=tenant_id,
                    user_id=user.id,
                    role=demo_user.role,
                    is_active=True,
                )
                session.add(membership)
            else:
                membership.role = demo_user.role
                membership.is_active = True

        pending_email = f"demo.invite+{tenant_slug}@{EMAIL_DOMAIN}"
        existing_pending = session.query(TenantInvitation).filter_by(tenant_id=tenant_id, email=pending_email, status="pending").first()
        if not existing_pending:
            raw_token = secrets.token_urlsafe(16)
            token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            invitation = TenantInvitation(
                tenant_id=tenant_id,
                email=pending_email,
                name="Demo Pending Invite",
                role="viewer",
                token_hash=token_hash,
                expires_at=datetime.utcnow() + timedelta(days=30),
                status="pending",
                invited_by_user_id=None,
            )
            session.add(invitation)

        session.commit()


def cleanup_demo_users(tenant_id: int, tenant_slug: str) -> None:
    demo_emails = [user.email for user in build_demo_users(tenant_slug)] + [f"demo.invite+{tenant_slug}@{EMAIL_DOMAIN}"]
    with ControlSessionLocal() as session:
        invitation_rows = session.query(TenantInvitation).filter(TenantInvitation.email.in_(demo_emails)).all()
        for invitation in invitation_rows:
            session.delete(invitation)

        users = session.query(GlobalUser).filter(GlobalUser.email.in_(demo_emails)).all()
        for user in users:
            session.query(TenantMembership).filter_by(tenant_id=tenant_id, user_id=user.id).delete()
            session.delete(user)

        session.commit()


def _quality_flag_set(quality: str) -> list[int]:
    if quality == "high":
      return sorted(random.sample(POSITIVE_FLAGS, 7))
    if quality == "medium":
      return sorted(random.sample(NEUTRAL_FLAGS, 5) + random.sample(NEGATIVE_FLAGS, 1))
    return sorted(random.sample(NEUTRAL_FLAGS, 2) + random.sample(NEGATIVE_FLAGS, 3))


def _sentiment_label(quality: str) -> tuple[int, str]:
    if quality == "high":
        return random.randint(68, 91), "positive"
    if quality == "medium":
        return random.randint(42, 67), "neutral"
    return random.randint(12, 39), "negative"


def _emotion_scores(label: str) -> str:
    if label == "positive":
        data = {"joy": 0.58, "trust": 0.22, "neutral": 0.14, "anger": 0.03, "sadness": 0.03}
    elif label == "neutral":
        data = {"joy": 0.18, "trust": 0.21, "neutral": 0.46, "anger": 0.08, "sadness": 0.07}
    else:
        data = {"joy": 0.04, "trust": 0.08, "neutral": 0.16, "anger": 0.43, "sadness": 0.29}
    return json.dumps(data)


def _call_diarization(agent: str, quality: str) -> tuple[str, str]:
    title, summary, dialog = random.choice(CALL_SCRIPT_TEMPLATES)
    lines: list[str] = []
    transcript_parts: list[str] = [summary]
    cursor = 0
    for speaker, text in dialog:
        line = text.format(agent=agent)
        duration = random.randint(8, 16)
        lines.append(f"[{cursor:.2f} - {cursor + duration:.2f}] {speaker}: {line}")
        transcript_parts.append(line)
        cursor += duration
    if quality == "low":
        lines.append(f"[{cursor:.2f} - {cursor + 10:.2f}] SPEAKER_00: I may not be able to confirm that accurately right now.")
        transcript_parts.append("I may not be able to confirm that accurately right now.")
    return "\n".join(lines), " ".join(transcript_parts)


def _chat_diarization(agent: str, quality: str) -> tuple[str, str]:
    title, summary, dialog = random.choice(CHAT_SCRIPT_TEMPLATES)
    lines: list[str] = []
    transcript_parts: list[str] = [summary]
    cursor = 0
    for speaker, text in dialog:
        line = text.format(agent=agent)
        duration = random.randint(4, 9)
        lines.append(f"[{cursor:.2f} - {cursor + duration:.2f}] {speaker}: {line}")
        transcript_parts.append(line)
        cursor += duration
    if quality == "low":
        transcript_parts.append("Customer requested a clearer response after repeated delays.")
    return "\n".join(lines), " ".join(transcript_parts)


def _email_payload() -> tuple[str, str]:
    _, summary, body = random.choice(EMAIL_SCRIPT_TEMPLATES)
    structured = "\n".join([
        "Header Summary",
        "priority: medium",
        "channel: email",
        "follow_up_required: yes",
        f"seed_marker: {MARKER}",
    ])
    return body, structured


def _note_text(channel: str, quality: str) -> str:
    return f"{MARKER} | Demo reviewer note for {channel} item marked {quality}. Coaching opportunity captured for UI showcase."


def _tags_for(channel: str, quality: str) -> list[str]:
    base = [f"demo-{channel}", "seeded"]
    if quality == "high":
        base.append("best-practice")
    elif quality == "medium":
        base.append("watchlist")
    else:
        base.append("priority-review")
    return base


def _call_audit_payload(agent: str, transcription_id: int, created_at: datetime, quality: str) -> CallAudit:
    return CallAudit(
        transcription_id=transcription_id,
        audit_date=created_at,
        call_date=created_at,
        call_id=f"DEMO-CALL-{transcription_id}",
        mobile_number=f"90000{transcription_id:05d}"[:10],
        agent_id=f"AG-{transcription_id:04d}",
        agent_name=agent,
        xlite_no=f"XL-{transcription_id:04d}",
        process_name="Retention",
        auditor_name="Demo QA Lead",
        auditor_comments=f"{MARKER} | Structured demo call audit created for premium UI preview.",
        appropriate_greeting=True,
        is_voice_quality_fine=quality != "low",
        provide_customer_relevant_info=quality != "low",
        polite_on_call=True,
        active_listening=quality != "low",
        explained_hold_time_dead_air=quality == "high",
        asked_caller_satisfaction=quality != "low",
        proper_call_closure=quality != "low",
        aht_seconds=random.randint(75, 180),
        aht_score=8 if quality == "high" else 4 if quality == "medium" else 0,
        score_without_fatal=92 if quality == "high" else 73 if quality == "medium" else 46,
        final_score_with_fatal=89 if quality == "high" else 68 if quality == "medium" else 38,
        result="Pass" if quality == "high" else "Needs Improvement" if quality == "medium" else "Fail",
        feedback=f"{MARKER} | Demo audit feedback for {agent}.",
        created_at=created_at,
        updated_at=created_at,
        created_by=MARKER,
    )


def _insert_sql(session, query: str, params: dict) -> None:
    session.execute(text(query), params)


def cleanup_tenant_demo_data(tenant_id: int) -> None:
    with tenant_session_scope(tenant_id) as session:
        transcription_ids = [
            row[0]
            for row in session.query(Transcription.transcription_id)
            .filter(Transcription.created_by == MARKER)
            .all()
        ]

        if transcription_ids:
            _insert_sql(session, "DELETE FROM winaudit.call_tags WHERE transcription_id = ANY(:ids)", {"ids": transcription_ids})
            _insert_sql(session, "DELETE FROM winaudit.call_notes WHERE transcription_id = ANY(:ids)", {"ids": transcription_ids})
            _insert_sql(session, "DELETE FROM winaudit.anomaly_log WHERE transcription_id = ANY(:ids)", {"ids": transcription_ids})
            session.query(CallAudit).filter(CallAudit.transcription_id.in_(transcription_ids)).delete(synchronize_session=False)
            session.query(CallMetrics).filter(CallMetrics.transcription_id.in_(transcription_ids)).delete(synchronize_session=False)
            session.query(ClassificationFlags).filter(ClassificationFlags.transcription_id.in_(transcription_ids)).delete(synchronize_session=False)
            session.query(TranscriptionEvents).filter(TranscriptionEvents.transcription_id.in_(transcription_ids)).delete(synchronize_session=False)
            session.query(Transcription).filter(Transcription.transcription_id.in_(transcription_ids)).delete(synchronize_session=False)

        _insert_sql(session, "DELETE FROM winaudit.log_events WHERE created_by = :marker OR event_source LIKE 'demo.seed.%'", {"marker": MARKER})
        _insert_sql(session, "DELETE FROM winaudit.call_notes WHERE note_text LIKE :marker", {"marker": f"{MARKER}%"})
        session.query(CallAudit).filter(CallAudit.created_by == MARKER).delete(synchronize_session=False)
        session.commit()


def seed_tenant_demo_data(tenant_id: int) -> None:
    random.seed(20260317)
    with tenant_session_scope(tenant_id) as session:
        now = datetime.utcnow().replace(hour=11, minute=0, second=0, microsecond=0)

        blueprints: list[tuple[str, int]] = [
            ("call", 18),
            ("chat", 16),
            ("email", 14),
        ]

        offset = 0
        for channel, count in blueprints:
            agents = CHANNEL_AGENTS[channel]
            for index in range(count):
                created_at = now - timedelta(days=(index % 28), hours=(index % 5) * 2 + offset)
                quality = "high" if index % 5 in (0, 1) else "medium" if index % 5 in (2, 3) else "low"
                agent = agents[index % len(agents)]
                sentiment_score, sentiment_label = _sentiment_label(quality)

                if channel == "call":
                    diarization, transcript = _call_diarization(agent, quality)
                    item_name = f"DEMO-CALL-{index + 1:03d}.wav"
                    duration = random.randint(95, 240)
                elif channel == "chat":
                    diarization, transcript = _chat_diarization(agent, quality)
                    item_name = f"DEMO-CHAT-{index + 1:03d}.txt"
                    duration = random.randint(25, 90)
                else:
                    transcript, diarization = _email_payload()
                    item_name = f"DEMO-EMAIL-{index + 1:03d}.eml"
                    duration = random.randint(0, 15)

                transcription = Transcription(
                    analysis_type=channel,
                    audio=transcript,
                    diarization=diarization,
                    audio_file_name=item_name,
                    agent_name=agent,
                    call_duration_sec=duration,
                    call_start_time=created_at - timedelta(seconds=duration or 1),
                    created_at=created_at,
                    updated_at=created_at,
                    created_by=MARKER,
                )
                session.add(transcription)
                session.flush()

                session.add(
                    TranscriptionEvents(
                        transcription_id=transcription.transcription_id,
                        classification_status=1,
                    )
                )

                for classification_id in _quality_flag_set(quality):
                    session.add(
                        ClassificationFlags(
                            transcription_id=transcription.transcription_id,
                            classification_id=classification_id,
                            created_at=created_at,
                            created_by=MARKER,
                            updated_at=created_at,
                        )
                    )

                session.add(
                    CallMetrics(
                        transcription_id=transcription.transcription_id,
                        total_silence_time=random.randint(8, 52) if channel == "call" else random.randint(0, 8),
                        silence_count=random.randint(1, 9) if channel == "call" else random.randint(0, 2),
                        talk_over_count=random.randint(0, 6) if channel == "call" else random.randint(0, 2),
                        talk_over_percentage=random.randint(3, 28) if channel == "call" else random.randint(0, 8),
                        speaker_talk_times=json.dumps({"speaker_0": random.randint(45, 125), "speaker_1": random.randint(38, 116)}),
                        sentiment_score=sentiment_score,
                        sentiment_label=sentiment_label,
                        emotion_scores=_emotion_scores(sentiment_label),
                        created_at=created_at,
                        updated_at=created_at,
                    )
                )

                if channel == "call":
                    session.add(_call_audit_payload(agent, transcription.transcription_id, created_at, quality))

                tags = _tags_for(channel, quality)
                for tag in tags:
                    _insert_sql(
                        session,
                        """
                        INSERT INTO winaudit.call_tags (transcription_id, tag, created_by, created_at)
                        VALUES (:transcription_id, :tag, :created_by, :created_at)
                        ON CONFLICT (transcription_id, tag) DO NOTHING
                        """,
                        {
                            "transcription_id": transcription.transcription_id,
                            "tag": tag,
                            "created_by": MARKER,
                            "created_at": created_at,
                        },
                    )

                _insert_sql(
                    session,
                    """
                    INSERT INTO winaudit.call_notes (transcription_id, user_id, note_text, timestamp_sec, created_at)
                    VALUES (:transcription_id, NULL, :note_text, :timestamp_sec, :created_at)
                    """,
                    {
                        "transcription_id": transcription.transcription_id,
                        "note_text": _note_text(channel, quality),
                        "timestamp_sec": random.randint(6, max(duration, 8)) if duration else None,
                        "created_at": created_at,
                    },
                )

                if quality == "low":
                    _insert_sql(
                        session,
                        """
                        INSERT INTO winaudit.anomaly_log (transcription_id, anomaly_type, anomaly_details, severity_score, resolved, created_at)
                        VALUES (:transcription_id, :anomaly_type, :anomaly_details, :severity_score, 0, :created_at)
                        """,
                        {
                            "transcription_id": transcription.transcription_id,
                            "anomaly_type": f"{channel}_quality_risk",
                            "anomaly_details": f"{MARKER} | Demo anomaly for low-quality {channel} interaction.",
                            "severity_score": random.randint(68, 96),
                            "created_at": created_at,
                        },
                    )

                _insert_sql(
                    session,
                    """
                    INSERT INTO winaudit.log_events (event_type, event_source, event_description, created_at, created_by)
                    VALUES (:event_type, :event_source, :event_description, :created_at, :created_by)
                    """,
                    {
                        "event_type": "demo_seed",
                        "event_source": f"demo.seed.{channel}",
                        "event_description": f"Seeded demo {channel} interaction {transcription.audio_file_name}",
                        "created_at": created_at,
                        "created_by": MARKER,
                    },
                )

            offset += 1

        session.commit()


def load_tenant_or_exit(tenant_id: int) -> Tenant:
    with ControlSessionLocal() as session:
        tenant = session.query(Tenant).filter_by(id=tenant_id, is_active=True).first()
        if not tenant:
            raise SystemExit(f"Tenant {tenant_id} not found or inactive.")
        return tenant


def run_seed(tenant_id: int) -> None:
    tenant = load_tenant_or_exit(tenant_id)
    cleanup_demo_users(tenant_id, tenant.slug)
    cleanup_tenant_demo_data(tenant_id)
    ensure_demo_users(tenant_id, tenant.slug)
    seed_tenant_demo_data(tenant_id)
    print(f"Seeded removable demo data for tenant {tenant.id} ({tenant.slug}).")
    print(f"Marker: {MARKER}")
    print(f"Demo user password: {DEMO_PASSWORD}")


def run_cleanup(tenant_id: int) -> None:
    tenant = load_tenant_or_exit(tenant_id)
    cleanup_demo_users(tenant_id, tenant.slug)
    cleanup_tenant_demo_data(tenant_id)
    print(f"Removed demo data for tenant {tenant.id} ({tenant.slug}).")
    print(f"Marker: {MARKER}")


def run_status(tenant_id: int) -> None:
    tenant = load_tenant_or_exit(tenant_id)
    with tenant_session_scope(tenant_id) as session:
        rows = (
            session.query(Transcription.analysis_type, func.count(Transcription.transcription_id))
            .filter(Transcription.created_by == MARKER)
            .group_by(Transcription.analysis_type)
            .order_by(Transcription.analysis_type)
            .all()
        )
        log_count = session.execute(
            text("SELECT count(1) FROM winaudit.log_events WHERE created_by = :marker"),
            {"marker": MARKER},
        ).scalar()

    with ControlSessionLocal() as session:
        user_count = session.execute(
            text("SELECT count(1) FROM platform.users WHERE email LIKE :email_pattern"),
            {"email_pattern": f"%@{EMAIL_DOMAIN}"},
        ).scalar()

    print(f"Tenant: {tenant.id} ({tenant.slug})")
    print(f"Marker: {MARKER}")
    print("Seeded transcriptions by channel:")
    for analysis_type, count in rows:
        print(f"  - {analysis_type}: {count}")
    print(f"Audit log entries: {log_count}")
    print(f"Demo control users: {user_count}")


def main() -> None:
    args = parse_args()
    if args.action == "cleanup":
        run_cleanup(args.tenant_id)
        return
    if args.action == "status":
        run_status(args.tenant_id)
        return
    if args.action == "seed":
        run_seed(args.tenant_id)
        return
    run_cleanup(args.tenant_id)
    run_seed(args.tenant_id)


if __name__ == "__main__":
    main()
