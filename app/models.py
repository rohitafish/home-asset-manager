from datetime import date, datetime
from decimal import Decimal
from enum import Enum

from sqlalchemy import Column, Numeric, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.clock import utcnow_naive


class AssetType(str, Enum):
    end_user_device = "end_user_device"
    mobile = "mobile"
    server = "server"
    network_device = "network_device"
    iot = "iot"
    removable_media = "removable_media"
    cloud_service = "cloud_service"
    software = "software"


class Criticality(str, Enum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"


class LifecycleStatus(str, Enum):
    discovered = "discovered"
    active = "active"
    decommissioned = "decommissioned"


class Severity(str, Enum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"


class Exposure(str, Enum):
    internet_facing = "internet_facing"
    internal = "internal"


class FindingStatus(str, Enum):
    open = "open"
    mitigated = "mitigated"
    accepted = "accepted"
    closed = "closed"


class Location(SQLModel, table=True):
    """A physical room/space an asset can be assigned to (e.g. "Kitchen",
    "Lounge"). Deliberately flat -- not a building/floor/room hierarchy --
    since a single home doesn't need that much structure."""

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    description: str | None = None
    sort_order: int = 0


class Asset(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    asset_type: AssetType
    hostname: str | None = None
    hostname_locked: bool = False  # if True, discovery won't overwrite hostname
    hostname_source: str | None = None  # which collector last set hostname, for priority
    vendor: str | None = None
    vendor_locked: bool = False  # if True, discovery won't overwrite vendor
    model: str | None = None  # e.g. UniFi's device model, or a probe's identification
    firmware_version: str | None = None
    serial_number: str | None = Field(default=None, index=True)
    model_number: str | None = None  # e.g. Apple's "MGNR3B/A" or a UniFi SKU like "UDRULT"
    # When the model_number auto-guess last ran for this asset (success OR a
    # no-answer miss). Gates _autofill_model_number so a guess that comes back
    # "unknown" isn't re-attempted -- a fresh ~10s LLM call -- on every save.
    model_number_guess_attempted_at: datetime | None = None
    model_identifier: str | None = None  # e.g. Apple's "Macmini9,1"
    identity_locked: bool = False  # if True, discovery won't overwrite serial_number/model_number/model_identifier
    purchase_date: date | None = None
    purchase_price: Decimal | None = Field(default=None, sa_column=Column(Numeric(12, 2)))
    replacement_value: Decimal | None = Field(default=None, sa_column=Column(Numeric(12, 2)))
    warranty_expiry: date | None = None
    owner: str | None = None
    custodian: str | None = None
    criticality: Criticality = Criticality.medium
    classification: str | None = None
    lifecycle_status: LifecycleStatus = LifecycleStatus.discovered
    is_internet_facing: bool = False
    # Independent of criticality -- a cheap smart plug can legitimately be
    # high criticality (attack-surface concern) while being worth nothing
    # for insurance. Gates the Valuables page's default view
    # (_valuables_query in app/routers/dashboard.py); doesn't affect
    # anything else. Defaults True so an existing/new asset is visible
    # there until someone explicitly says otherwise.
    is_valuable: bool = True
    first_seen: datetime = Field(default_factory=utcnow_naive)
    last_seen: datetime = Field(default_factory=utcnow_naive)
    source: str | None = None
    location_id: int | None = Field(default=None, foreign_key="location.id", index=True)
    position: str | None = None  # free-text detail, e.g. "socket behind the sofa"


class AssetInterface(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)
    mac: str | None = Field(default=None, index=True)
    ip: str | None = Field(default=None, index=True)
    vlan: int | None = None
    network_name: str | None = None  # e.g. "Sky", "Sunshine" -- from UniFi's /networks
    connection_type: str | None = None  # wired / wireless
    uplink_name: str | None = None
    vendor: str | None = None  # MAC OUI vendor, from nmap's host discovery
    last_seen: datetime = Field(default_factory=utcnow_naive)


class AssetService(SQLModel, table=True):
    # Enforced at the DB level (see migration d2b597cf4d6a) so nothing --
    # not just discovery/reconcile.py's own upsert -- can ever duplicate a
    # service again; a merge-path bug fixed in app/asset_children.py already
    # produced 13 real duplicate groups in production before this existed.
    __table_args__ = (UniqueConstraint("asset_id", "port", "protocol"),)

    id: int | None = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)
    port: int
    protocol: str = "tcp"
    product: str | None = None
    version: str | None = None
    banner: str | None = None
    last_seen: datetime = Field(default_factory=utcnow_naive)


class CIRelationship(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)
    related_asset_id: int = Field(foreign_key="asset.id", index=True)
    relationship_type: str  # e.g. "connected_via_ap", "uplinked_to_switch_port", "same_physical_device"
    detail: str | None = None


class SameDeviceDismissal(SQLModel, table=True):
    """Records that a user looked at a same-device candidate pair on
    /assets/investigate and judged the two assets NOT the same physical
    device, so find_same_device_candidates() should stop re-offering it.

    One row per pair, unlike CIRelationship's mirrored two-rows-per-link --
    asset_id_a is always the lower id, so there's no "direction" to mirror.

    evidence_fingerprint snapshots the identity fields the scorer actually
    reads (hostname, vendor, asset_type, interface MACs) at dismissal time.
    It deliberately excludes IP -- DHCP churn would otherwise re-offer every
    dismissed pair constantly -- and excludes the score itself, which drifts
    for an unrelated reason: the common-word stopword set in
    find_same_device_candidates depends on *all* assets' hostnames, so
    adding an unrelated third device can shift an untouched pair's score.
    When a fresh fingerprint no longer matches the stored one, the pair is
    offered again -- see find_same_device_candidates."""

    id: int | None = Field(default=None, primary_key=True)
    asset_id_a: int = Field(foreign_key="asset.id", index=True)
    asset_id_b: int = Field(foreign_key="asset.id", index=True)
    evidence_fingerprint: str
    dismissed_at: datetime = Field(default_factory=utcnow_naive)

    __table_args__ = (UniqueConstraint("asset_id_a", "asset_id_b"),)


class AssetNote(SQLModel, table=True):
    """Append-only investigation log entry for an asset. Replaces the old
    single overwritable asset.notes field so the history of an investigation
    (yours or Claude's) is never lost."""

    id: int | None = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)
    created_at: datetime = Field(default_factory=utcnow_naive)
    author: str = "user"  # "user" | "claude" | "imported"
    body: str


class ProbeResult(SQLModel, table=True):
    """Raw evidence from a read-only identification probe (see probes/) run
    against one of an asset's interfaces. facts/suggestions are stored as
    JSON text -- no JSON column type is used elsewhere in this schema, so a
    plain string (parsed with json.loads by callers) keeps this consistent
    with the rest of the app rather than introducing a new column style."""

    id: int | None = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)
    probe_name: str
    target_ip: str | None = None
    ran_at: datetime = Field(default_factory=utcnow_naive)
    ok: bool
    summary: str
    facts_json: str | None = None
    suggestions_json: str | None = None
    raw: str | None = None


class ChatMessage(SQLModel, table=True):
    """One turn of the per-asset Claude investigation chat. content_json is
    the verbatim Anthropic content-block list (text/tool_use/tool_result/
    thinking blocks), not just extracted text -- replaying the raw blocks is
    what makes tool_use/tool_result pairing round-trip correctly on the next
    turn."""

    id: int | None = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)
    role: str  # "user" | "assistant"
    content_json: str
    created_at: datetime = Field(default_factory=utcnow_naive)


class ChangeProposal(SQLModel, table=True):
    """A change Claude drafted but did not make. Nothing here is applied to
    the asset until a human clicks Apply (see app/assistant.py)."""

    id: int | None = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)  # the target of the change
    # The asset whose chat produced this proposal. Differs from asset_id when a
    # multi-asset document (e.g. one invoice covering several devices) was
    # analysed on one asset's page but proposes changes to others -- the origin
    # is what lets that asset's panel surface the cross-asset proposals.
    origin_asset_id: int | None = Field(default=None, foreign_key="asset.id", index=True)
    kind: str  # "set_field" | "add_note" | "set_location" | "link_same_device"
    payload_json: str
    rationale: str | None = None
    status: str = "pending"  # "pending" | "applied" | "discarded"
    created_at: datetime = Field(default_factory=utcnow_naive)
    applied_at: datetime | None = None


class DiscoveryRun(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    source: str  # unifi / nmap
    started_at: datetime = Field(default_factory=utcnow_naive)
    finished_at: datetime | None = None
    status: str = "running"  # running / completed / failed
    summary: str | None = None


class Vulnerability(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    cve_id: str = Field(unique=True, index=True)
    cvss_score: float | None = None
    severity: Severity | None = None
    epss_score: float | None = None
    kev_flag: bool = False
    description: str | None = None
    published_date: datetime | None = None
    updated_at: datetime = Field(default_factory=utcnow_naive)


class AiUsage(SQLModel, table=True):
    """One row per billed Claude API call (see app/assistant.py's
    _log_usage) -- the spend ledger behind the chat panel's budget display
    and enforcement (assistant.budget_block_reason). Written for both call
    sites: the chat tool loop (call_site="chat", one row per loop
    iteration) and the one-shot model-number guess
    (call_site="model_number_guess").

    asset_id is nullable defensively -- both current call sites always have
    one, but nothing here should assume a future call site will too.

    model is the model *as served* (resp.model), not necessarily the
    ANTHROPIC_MODEL configured -- run_chat_turn's server-side refusal
    fallback can serve a different model than requested.

    cost_usd is nullable -- see app/ai_pricing.py's cost_usd(): a model
    that isn't in the rate table (including anything served via
    OpenRouter) can't be priced without guessing, so it's left NULL rather
    than written as a misleading 0. Postgres's SUM() already skips NULLs,
    which is exactly the "unknown, not zero" behaviour budget enforcement
    needs -- no special-casing required at query time."""

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow_naive, index=True)
    asset_id: int | None = Field(default=None, foreign_key="asset.id", index=True)
    call_site: str  # "chat" | "model_number_guess"
    provider: str  # "anthropic" | "openrouter"
    model: str | None = None
    iteration: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    stop_reason: str | None = None
    cost_usd: Decimal | None = Field(default=None, sa_column=Column(Numeric(10, 6)))


class AppSetting(SQLModel, table=True):
    """Generic key/value settings store, editable from the dashboard UI
    without an .env edit + launchd restart. First (and currently only) use:
    the "ai_assistant_enabled" kill switch -- see
    assistant.budget_block_reason(). Deliberately generic rather than a
    single-purpose boolean column, so a future in-app toggle doesn't need
    another migration."""

    key: str = Field(primary_key=True)
    value: str
    updated_at: datetime = Field(default_factory=utcnow_naive)


class Finding(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)
    vulnerability_id: int | None = Field(default=None, foreign_key="vulnerability.id")
    ad_hoc_title: str | None = None
    severity: Severity
    exposure: Exposure = Exposure.internal
    detected_date: datetime = Field(default_factory=utcnow_naive)
    sla_due_date: datetime | None = None
    status: FindingStatus = FindingStatus.open
    closed_date: datetime | None = None
    evidence: str | None = None
    source: str | None = None


class SoftwareItem(SQLModel, table=True):
    """One distinct piece of software across every machine -- the row the
    Software tab shows. `key` is the cross-source match key built by
    discovery/software_import.py's software_key() (so Homebrew's "git", apt's
    "git" and a Windows "Git" land on one item); `name` is the nicest display
    name seen so far. The operating system itself is never an item -- it is
    recorded on the hardware/VM asset (Asset.firmware_version and friends),
    and the importer drops kernel/OS-release packages before they get here."""

    id: int | None = Field(default=None, primary_key=True)
    key: str = Field(unique=True, index=True)
    name: str
    publisher: str | None = None
    description: str | None = None
    homepage: str | None = None
    # endoflife.date product slug this item maps to (None = not tracked
    # there, or not looked up yet). Set by discovery/software_eol.py.
    eol_product: str | None = None
    first_seen: datetime = Field(default_factory=utcnow_naive)


class SoftwareNote(SQLModel, table=True):
    """Append-only review note on a piece of software, shown in the Software
    tab's Notes column -- what was checked and decided ("9.9.9 is the newest
    Windows build the vendor offers"), so the next review of a red or amber row
    starts from that rather than from scratch. Append-only for the same reason
    as AssetNote: an earlier finding is never overwritten. An item with notes
    is kept when no machine has it any more (discovery/software_import.py), so
    reinstalling the software brings its notes back."""

    id: int | None = Field(default=None, primary_key=True)
    software_id: int = Field(foreign_key="softwareitem.id", index=True)
    created_at: datetime = Field(default_factory=utcnow_naive)
    author: str = "user"  # "user" | "claude"
    body: str


class SoftwareInstall(SQLModel, table=True):
    """One item installed on one machine, as one package manager sees it.
    Stores facts only -- the red/amber/green grade is computed from these at
    render time (app/software_risk.py) so an age threshold crossed overnight
    shows up without a re-import. Replaced wholesale per asset on every
    import of that machine (first_seen is carried over by key), so a package
    removed from a machine disappears from the tab on its next collection.

    No unique constraint on purpose: an asset merge (app/asset_children.py)
    re-points these rows generically and could otherwise collide; the next
    import of the survivor collapses any duplicates."""

    id: int | None = Field(default=None, primary_key=True)
    software_id: int = Field(foreign_key="softwareitem.id", index=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)
    source: str  # brew | brew-cask | app | apt | snap | flatpak | windows | appx | nodejs | npm
    package_name: str  # the name inside that source, e.g. "python@3.12"
    category: str = "application"  # application | library | system
    version: str | None = None
    published_date: date | None = None  # publication date of the installed version
    published_source: str | None = None  # where published_date came from
    installed_date: date | None = None
    update_available: bool = False
    latest_version: str | None = None
    security_update: bool = False  # the pending update is a security fix
    deprecated: bool = False
    disabled: bool = False  # Homebrew: disabled formula/cask (unmaintained)
    orphaned: bool = False  # apt: no configured repository offers it any more
    intel_only: bool = False  # macOS app that needs Rosetta on Apple silicon
    # Known vulnerabilities from the machine's own scanner (brew vulns), as
    # JSON text: [{"id", "severity", "fixed"}]. NULL = not scanned; "[]" =
    # scanned, nothing found. Same JSON-in-text convention as ProbeResult.
    vulns_json: str | None = None
    # endoflife.date facts for the release cycle this version belongs to.
    eol_cycle: str | None = None
    eol_date: date | None = None
    upstream_latest: str | None = None
    upstream_latest_date: date | None = None
    first_seen: datetime = Field(default_factory=utcnow_naive)
    last_seen: datetime = Field(default_factory=utcnow_naive)


class SoftwareHost(SQLModel, table=True):
    """When each machine's software was last collected, and what it runs.
    One row per asset (kept to one by the importer)."""

    id: int | None = Field(default=None, primary_key=True)
    asset_id: int = Field(foreign_key="asset.id", index=True)
    collected_at: datetime = Field(default_factory=utcnow_naive)
    # The machine's own hostname as its collector reported it -- a fallback
    # match for the next import when its MAC has changed (private Wi-Fi
    # addresses rotate).
    hostname: str | None = None
    platform: str  # darwin | linux | windows
    os_name: str | None = None
    os_version: str | None = None
    package_count: int = 0
    # Collector notes worth surfacing ("brew vulns unavailable", ...), JSON list.
    notes_json: str | None = None
