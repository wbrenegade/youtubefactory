"""SaaS data model (SQLAlchemy 2.0). PostgreSQL in SAAS mode; temporary SQLite/PostgreSQL in TEST mode.

Every customer-owned row carries workspace_id. Tenant scoping is enforced by saas/tenancy.py, never by the frontend.
Schema changes are made ONLY through Alembic migrations in saas/migrations (tests assert the migrated schema == these models).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, MetaData, String, Text, UniqueConstraint, false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {"ix": "ix_%(column_0_label)s", "uq": "uq_%(table_name)s_%(column_0_name)s", "ck": "ck_%(table_name)s_%(constraint_name)s",
          "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s", "pk": "pk_%(table_name)s"}


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


TS = DateTime(timezone=True)


# ---------------------------------------------------------------- identity (revision 0001)

class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")  # active | pending_approval | disabled | deleted
    email_verified_at: Mapped[datetime | None] = mapped_column(TS)
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(TS)
    failed_logins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(TS)
    notification_prefs: Mapped[dict[str, Any] | None] = mapped_column(JSON)          # rev 0003: email preferences


class Workspace(Base):
    __tablename__ = "workspaces"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")  # active | deletion_pending | deleted
    deletion_requested_at: Mapped[datetime | None] = mapped_column(TS)
    deletion_scheduled_for: Mapped[datetime | None] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    # rev 0003: enforcement without deleting data (suspend / disable generation / disable publishing)
    generation_disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    publishing_disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    enforcement_reason: Mapped[str | None] = mapped_column(String(300))
    # rev 0007: referrals (code shared by this workspace; the workspace whose code was used at signup)
    referral_code: Mapped[str | None] = mapped_column(String(16), unique=True)
    referred_by: Mapped[str | None] = mapped_column(String(36), index=True)
    # rev 0014: the narrator new videos use unless a topic picks one ("kokoro:<id>" | "clone:<voice_clones.id>") and the pace
    voice: Mapped[str | None] = mapped_column(String(60))
    pace: Mapped[str | None] = mapped_column(String(12))
    # rev 0016: background music new videos get unless a topic picks: "none" | a music.MOODS mood; NULL = "auto" (by video type)
    music: Mapped[str | None] = mapped_column(String(16))
    # rev 0018: saved video designs {"saved": [{id, name, style, design}], "defaultId"}
    designs: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class WorkspaceMembership(Base):
    __tablename__ = "workspace_memberships"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id", name="uq_membership_workspace_user"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="owner")  # owner | admin | member
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)   # SHA-256 of the cookie token; raw token never stored
    csrf_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    reauthenticated_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(200))


class AuthToken(Base):
    """Single-use email verification / password reset tokens (hash only)."""
    __tablename__ = "auth_tokens"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)  # verify_email | reset_password
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(TS)


class Invite(Base):
    __tablename__ = "invites"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    note: Mapped[str | None] = mapped_column(String(200))
    max_uses: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    uses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(TS)
    created_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)                             # rev 0003


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow, index=True)
    actor_user_id: Mapped[str | None] = mapped_column(String(36))
    workspace_id: Mapped[str | None] = mapped_column(String(36), index=True)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(40))
    target_id: Mapped[str | None] = mapped_column(String(80))
    request_id: Mapped[str | None] = mapped_column(String(40))
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)


# ---------------------------------------------------------------- product, billing, jobs (revision 0002)

class Channel(Base):
    __tablename__ = "channels"
    __table_args__ = (UniqueConstraint("workspace_id", "youtube_channel_id", name="uq_channels_workspace_youtube"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    youtube_channel_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)  # only from the authenticated YouTube API
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    handle: Mapped[str | None] = mapped_column(String(100))
    thumbnail_url: Mapped[str | None] = mapped_column(String(500))
    domain_profile: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="connected")  # connected | revoked | disconnected
    default_visibility: Mapped[str] = mapped_column(String(10), nullable=False, default="private")
    category_id: Mapped[str] = mapped_column(String(4), nullable=False, default="27")
    made_for_kids: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    connected_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    disconnected_at: Mapped[datetime | None] = mapped_column(TS)


class YouTubeCredential(Base):
    """Encrypted OAuth refresh token for ONE channel of ONE workspace. Never sent to the browser."""
    __tablename__ = "youtube_credentials"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, unique=True)
    encrypted_refresh_token: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_version: Mapped[str] = mapped_column(String(16), nullable=False, default="v1")
    scopes: Mapped[str] = mapped_column(Text, nullable=False)
    google_subject: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    last_refreshed_at: Mapped[datetime | None] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)


class OAuthState(Base):
    __tablename__ = "oauth_states"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    state_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)        # connect_channel | reconnect_channel
    target_channel_id: Mapped[str | None] = mapped_column(String(36))       # for reconnect: the factory channel row
    encrypted_code_verifier: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)  # PKCE
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(TS)


class Topic(Base):
    __tablename__ = "topics"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    domain: Mapped[str] = mapped_column(String(40), nullable=False, default="general_education")
    notes: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(24), nullable=False, default="manual")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ready")  # ready | in_production | used
    created_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    character_id: Mapped[str | None] = mapped_column(ForeignKey("characters.id", ondelete="SET NULL"))   # revision 0004 (Pro)
    clip_model: Mapped[str | None] = mapped_column(String(16))   # revision 0005: AI video clips "kling" | "seedance" | "none"; NULL = the default model
    series_id: Mapped[str | None] = mapped_column(String(36), index=True)   # revision 0012: the series (automation profile) this episode belongs to
    episode: Mapped[int | None] = mapped_column(Integer)                    # revision 0012: episode number within its series
    style: Mapped[str | None] = mapped_column(String(40))                   # revision 0013: themes/<id> picked by the customer; NULL = rotate looks
    voice: Mapped[str | None] = mapped_column(String(60))                   # revision 0014: narrator for this topic; NULL = the workspace default
    pace: Mapped[str | None] = mapped_column(String(12))                    # revision 0014: relaxed | natural | brisk; NULL = workspace default
    format: Mapped[str | None] = mapped_column(String(16))                  # revision 0015: explainer|list|news|story|commentary; NULL = detect from title
    music: Mapped[str | None] = mapped_column(String(16))                   # revision 0016: "none" | a music.MOODS mood | "auto"; NULL = workspace default
    clip_source: Mapped[str | None] = mapped_column(String(8))              # revision 0017: "both" | "mine" (the customer's clips); NULL = FaceFree picks
    design: Mapped[dict[str, Any] | None] = mapped_column(JSON)            # revision 0018: own colours/fonts/layout (core/design.py); NULL = the look as is


class FootageClip(Base):
    """A video file the customer uploaded (revision 0015, Creator/Pro): their own recording for a commentary video, or (2026-12-17) a clip
    placed into a normal video (scripts/youtube_factory/user_clips.py).
    The file is an Asset (kind "footage"); FaceFree cuts highlights from it and narrates over them. consent_at: the customer confirmed
    they recorded it themselves or have the rights to use it."""
    __tablename__ = "footage_clips"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    topic_id: Mapped[str | None] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    label: Mapped[str | None] = mapped_column(String(120))                  # revision 0017: what the clip shows, e.g. "#3 Fallon and Morgan Freeman"
    asset_id: Mapped[str | None] = mapped_column(String(36))                # the Asset row, once the upload is complete
    seconds: Mapped[float] = mapped_column(Float, nullable=False)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    has_audio: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="uploading")   # uploading | ready
    storage_key: Mapped[str] = mapped_column(String(400), nullable=False)
    content_type: Mapped[str] = mapped_column(String(80), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    upload_id: Mapped[str | None] = mapped_column(String(400))              # the storage backend's multipart upload id while uploading
    parts: Mapped[list[Any] | None] = mapped_column(JSON)                   # [{"n": 1, "etag": "...", "size": 16777216}, ...]
    consent_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(TS)


class VoiceClone(Base):
    """A customer's own voice (revision 0014, Creator/Pro): a short recorded sample (an Asset, mono MP3) that fal.ai Chatterbox
    imitates when narrating. Recorded consent: the customer confirmed it is their voice or they have the speaker's permission."""
    __tablename__ = "voice_clones"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    sample_asset_id: Mapped[str] = mapped_column(String(36), nullable=False)
    seconds: Mapped[float] = mapped_column(Float, nullable=False)
    consent_text: Mapped[str] = mapped_column(Text, nullable=False)
    consent_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(TS)


class Character(Base):
    """A customer's recurring AI character (Pro): one reference image keeps its look the same in every scene and video (revision 0004)."""
    __tablename__ = "characters"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    style: Mapped[str] = mapped_column(String(32), nullable=False, default="illustrated")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="drawing")   # drawing | ready | failed
    reference_asset_id: Mapped[str | None] = mapped_column(String(36))
    job_id: Mapped[str | None] = mapped_column(String(36))
    message: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(TS)


class Video(Base):
    __tablename__ = "videos"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id", ondelete="SET NULL"))
    channel_id: Mapped[str | None] = mapped_column(ForeignKey("channels.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="generating")  # generating|ready|needs_attention|failed|publishing|published|publish_unknown
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    video_asset_id: Mapped[str | None] = mapped_column(String(36))
    thumbnail_asset_id: Mapped[str | None] = mapped_column(String(36))
    accepted_by: Mapped[str | None] = mapped_column(String(36))
    accepted_at: Mapped[datetime | None] = mapped_column(TS)
    youtube_video_id: Mapped[str | None] = mapped_column(String(32))
    published_at: Mapped[datetime | None] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    archived_at: Mapped[datetime | None] = mapped_column(TS)         # hidden from the main lists; revision 0010
    folder: Mapped[str | None] = mapped_column(String(60))          # the customer's own grouping; revision 0010


class GenerationJob(Base):
    __tablename__ = "generation_jobs"
    __table_args__ = (UniqueConstraint("workspace_id", "idempotency_key", name="uq_jobs_workspace_idem"),
                      Index("ix_jobs_state_priority", "state", "priority", "queued_at"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="generate")  # generate | publish
    topic_id: Mapped[str | None] = mapped_column(String(36))
    channel_id: Mapped[str | None] = mapped_column(String(36))
    video_id: Mapped[str | None] = mapped_column(String(36))
    automation_profile_id: Mapped[str | None] = mapped_column(String(36))
    requested_by: Mapped[str | None] = mapped_column(String(36))
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")  # manual | automation
    idempotency_key: Mapped[str] = mapped_column(String(80), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="QUEUED")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempt_id: Mapped[str | None] = mapped_column(String(36))
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_expires_at: Mapped[datetime | None] = mapped_column(TS)
    not_before: Mapped[datetime | None] = mapped_column(TS)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    completed_stages: Mapped[list[str] | None] = mapped_column(JSON)
    paid_stage_in_flight: Mapped[str | None] = mapped_column(String(20))   # set while a paid provider call may be running
    credit_state: Mapped[str] = mapped_column(String(16), nullable=False, default="none")  # none | reserved | committed | released
    public_message: Mapped[str | None] = mapped_column(String(500))
    internal_error: Mapped[str | None] = mapped_column(Text)             # redacted before storage; admin only
    cost_estimate: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    queued_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(TS)
    finished_at: Mapped[datetime | None] = mapped_column(TS)
    updated_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)


class JobEvent(Base):
    __tablename__ = "job_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("generation_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str | None] = mapped_column(String(500))
    attempt_id: Mapped[str | None] = mapped_column(String(36))
    worker_id: Mapped[str | None] = mapped_column(String(80))


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    video_id: Mapped[str | None] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(24), nullable=False)          # video | thumbnail | narration | image | upload | working
    storage_key: Mapped[str] = mapped_column(String(400), nullable=False, unique=True)
    content_type: Mapped[str] = mapped_column(String(80), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64))
    original_name: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(TS)


class AutomationProfile(Base):
    __tablename__ = "automation_profiles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)   # never ON by default
    schedule: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)          # weekdays, publish_time, timezone, production_lead_hours
    topic_strategy: Mapped[str] = mapped_column(String(20), nullable=False, default="MANUAL_QUEUE")
    ready_buffer: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    publishing: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    status_reason: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    series: Mapped[dict[str, Any] | None] = mapped_column(JSON)   # revision 0012: series settings (saas/series.py); NULL = a plain schedule


class AutomationSlot(Base):
    __tablename__ = "automation_slots"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    profile_id: Mapped[str] = mapped_column(ForeignKey("automation_profiles.id", ondelete="CASCADE"), nullable=False)
    slot_key: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    publish_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    production_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")  # queued | skipped | missed
    job_id: Mapped[str | None] = mapped_column(String(36))
    reason: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)


class AnalyticsConnection(Base):
    __tablename__ = "analytics_connections"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    last_sync_at: Mapped[datetime | None] = mapped_column(TS)
    next_sync_at: Mapped[datetime | None] = mapped_column(TS)
    last_error: Mapped[str | None] = mapped_column(String(500))
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AnalyticsDaily(Base):
    """API-DERIVED data (YouTube Analytics API). Subject to the retention policy in saas/analytics_service.py."""
    __tablename__ = "analytics_daily"
    __table_args__ = (UniqueConstraint("workspace_id", "channel_id", "video_key", "day", name="uq_analytics_daily_row"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), nullable=False)
    video_key: Mapped[str] = mapped_column(String(32), nullable=False, default="")   # "" = channel total
    day: Mapped[str] = mapped_column(String(10), nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    provisional: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fetched_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)


class Subscription(Base):
    __tablename__ = "subscriptions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, unique=True)
    plan_key: Mapped[str] = mapped_column(String(32), nullable=False, default="free_trial")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="trialing")  # trialing|active|past_due|canceled|unpaid|incomplete|expired
    stripe_customer_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    current_period_start: Mapped[datetime | None] = mapped_column(TS)
    current_period_end: Mapped[datetime | None] = mapped_column(TS)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status_changed_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    last_event_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)   # out-of-order webhook protection
    updated_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    billing_interval: Mapped[str | None] = mapped_column(String(8))   # rev 0007: "month" | "year" (None = month); allowances stay monthly


class WorkspaceAddon(Base):
    """A paid add-on (plans.json "addons", e.g. Cartoon Studio) on its OWN Stripe subscription, separate from the plan's (revision 0006).
    granted = given by an operator without Stripe (webhooks then leave it alone)."""
    __tablename__ = "workspace_addons"
    __table_args__ = (UniqueConstraint("workspace_id", "addon_key", name="uq_workspace_addons_workspace_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    addon_key: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="none")  # none|active|trialing|past_due|canceled|unpaid|incomplete|expired
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    current_period_start: Mapped[datetime | None] = mapped_column(TS)
    current_period_end: Mapped[datetime | None] = mapped_column(TS)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    granted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status_changed_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    last_event_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)


class CartoonShow(Base):
    """Cartoon Studio add-on: a customer's show bible (concept, audience, tone, cast with looks and Kokoro voices) (revision 0006)."""
    __tablename__ = "cartoon_shows"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    bible: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(TS)


class CartoonEpisode(Base):
    """One requested episode of a show; it becomes a normal Video (approve/download/publish) made by a 'cartoon' job (revision 0006)."""
    __tablename__ = "cartoon_episodes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    show_id: Mapped[str] = mapped_column(ForeignKey("cartoon_shows.id", ondelete="CASCADE"), nullable=False, index=True)
    video_id: Mapped[str | None] = mapped_column(String(36))
    job_id: Mapped[str | None] = mapped_column(String(36))
    title: Mapped[str | None] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, nullable=False)
    scenes_text: Mapped[str | None] = mapped_column(Text)
    length: Mapped[str] = mapped_column(String(16), nullable=False, default="standard")
    summary: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)


class UsageLedger(Base):
    """Append-only. Rows are never updated or deleted; credits are derived from these events."""
    __tablename__ = "usage_ledger"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    job_id: Mapped[str | None] = mapped_column(String(36), index=True)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=1)
    unit: Mapped[str] = mapped_column(String(16), nullable=False, default="video")
    period_key: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(300))
    cost_usd: Mapped[float | None] = mapped_column(Float)            # internal estimate, never shown to customers; NULL = unknown
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    cost_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSON)               # rev 0003: observed provider costs; None = unknown


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)       # Stripe event id
    type: Mapped[str] = mapped_column(String(80), nullable=False)
    created: Mapped[int] = mapped_column(Integer, nullable=False)
    received_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    status: Mapped[str] = mapped_column(String(20), nullable=False)      # processed | ignored | stale | failed
    detail: Mapped[str | None] = mapped_column(String(500))


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str | None] = mapped_column(String(1000))
    link: Mapped[str | None] = mapped_column(String(300))
    dedupe_key: Mapped[str | None] = mapped_column(String(160), unique=True)
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(TS)
    cleared_at: Mapped[datetime | None] = mapped_column(TS)          # hidden from Updates by Clear; kept so dedupe keys still hold; revision 0011


class EmailOutbox(Base):
    """Development/test email backend: messages are stored, never sent."""
    __tablename__ = "email_outbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    to_address: Mapped[str] = mapped_column(String(320), nullable=False)
    template: Mapped[str] = mapped_column(String(40), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(TS)
    # rev 0003: delivery tracking (OUTBOX | SANDBOX | LIVE_PROVIDER)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="stored", server_default="stored")  # stored|sent|suppressed|failed
    provider: Mapped[str | None] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(String(300))
    message_id: Mapped[str | None] = mapped_column(String(200))


class PlatformSetting(Base):
    __tablename__ = "platform_settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    updated_by: Mapped[str | None] = mapped_column(String(36))


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    worker_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)        # worker | scheduler
    last_seen: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    current_job_id: Mapped[str | None] = mapped_column(String(36))
    info: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class RateLimitBucket(Base):
    __tablename__ = "rate_limit_buckets"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    window_start: Mapped[int] = mapped_column(Integer, nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


# ---------------------------------------------------------------- revision 0003

class PublishAttempt(Base):
    """One attempt to publish one video to one channel. Never retried automatically when its outcome is uncertain (AMBIGUOUS)."""
    __tablename__ = "publish_attempts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), nullable=False)
    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), nullable=False, index=True)
    job_id: Mapped[str | None] = mapped_column(String(36))
    worker_attempt_id: Mapped[str | None] = mapped_column(String(36))
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="QUEUED")  # QUEUED|VALIDATING|UPLOADING|PROCESSING|SCHEDULED|PUBLISHED|FAILED|AMBIGUOUS|CANCELED
    youtube_video_id: Mapped[str | None] = mapped_column(String(32))
    visibility: Mapped[str] = mapped_column(String(10), nullable=False, default="private")
    publish_at: Mapped[datetime | None] = mapped_column(TS)
    request: Mapped[dict[str, Any] | None] = mapped_column(JSON)        # title/description/tags/category/flags (no secrets)
    diagnostic: Mapped[str | None] = mapped_column(String(500))        # safe, customer-visible
    reconciled_by: Mapped[str | None] = mapped_column(String(36))
    reconciliation: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(TS)
    finished_at: Mapped[datetime | None] = mapped_column(TS)


class ApiUsage(Base):
    """Platform-side ESTIMATE of Google API usage (not Google's authoritative quota)."""
    __tablename__ = "api_usage"
    __table_args__ = (UniqueConstraint("day", "api", "method", name="uq_api_usage_day_api_method"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    day: Mapped[str] = mapped_column(String(10), nullable=False)
    # yt_video_uploads | yt_general | yt_search (2026 granular buckets) | youtube_analytics | oauth;
    # "youtube_data" = rows recorded under the pre-2026 single-pool model (kept as recorded, never rewritten)
    api: Mapped[str] = mapped_column(String(32), nullable=False)
    method: Mapped[str] = mapped_column(String(48), nullable=False)
    calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class QuotaWindow(Base):
    """One row per (quota day, bucket). Reservations lock it so concurrent workers never overspend a bucket; exhausted_at is set
    when GOOGLE (not our estimate) reported the bucket's quota as used up for that day."""
    __tablename__ = "quota_windows"
    day: Mapped[str] = mapped_column(String(10), primary_key=True)          # America/Los_Angeles date
    bucket: Mapped[str] = mapped_column(String(24), primary_key=True)       # video_uploads | general | search
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    exhausted_at: Mapped[datetime | None] = mapped_column(TS)
    exhausted_reason: Mapped[str | None] = mapped_column(String(120))


class QuotaReservation(Base):
    """Capacity held for one upload attempt until its calls are recorded (settled) or it lapses."""
    __tablename__ = "quota_reservations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    day: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)        # e.g. "upload:<publish attempt id>"
    upload_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    general_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    search_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(TS, nullable=False)
    settled_at: Mapped[datetime | None] = mapped_column(TS)


class BusinessLogEvent(Base):
    """Table from migration 0008_business_logs, applied to production on 2026-11-07 from another copy of the project (signup and
    purchase log source). Nothing in this codebase writes to it; the model keeps the schema and the models in step."""
    __tablename__ = "business_log_events"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    workspace_id: Mapped[str | None] = mapped_column(String(36), index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class SupportRequest(Base):
    __tablename__ = "support_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(40))
    context: Mapped[dict[str, Any] | None] = mapped_column(JSON)         # safe ids only (never tokens)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    created_at: Mapped[datetime] = mapped_column(TS, nullable=False, default=utcnow)


TENANT_TABLES = ("channels", "youtube_credentials", "topics", "videos", "generation_jobs", "job_events", "assets", "automation_profiles",
                 "automation_slots", "analytics_connections", "analytics_daily", "subscriptions", "usage_ledger", "notifications",
                 "workspace_memberships", "auth_sessions", "publish_attempts", "support_requests")
