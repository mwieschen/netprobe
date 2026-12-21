"""ORM-Modelle. Der Import registriert alle Tabellen an der Metadata der Base."""

from app.models.audit import AuditLog
from app.models.capture import Capture
from app.models.capture_job import CaptureJob
from app.models.diagnostics import DiagnosticPreset, DiagnosticRun
from app.models.fault import FaultRun
from app.models.health_check import HealthCheckResult, HealthProbe
from app.models.iperf import IperfResult
from app.models.mtu import MtuTest
from app.models.ping import PingAggregate, PingJob, PingSample
from app.models.remote_probe import RemoteProbe
from app.models.report import Report
from app.models.retransmission import (
    RetransmissionTarget,
    RetransmissionTargetConfig,
    RetransmissionTest,
    RetransmissionTimelinePoint,
)
from app.models.settings import AppSetting
from app.models.speedtest import SpeedtestResult
from app.models.traceroute import GeoipCache, Traceroute, TracerouteHop, TracerouteTarget
from app.models.user import User
from app.models.voip import VoipServer, VoipTest
from app.models.wachtl import (
    WachtlAlertState,
    WachtlBandwidthRun,
    WachtlCheck,
    WachtlCommand,
    WachtlEnrollToken,
    WachtlEvent,
    WachtlFinding,
    WachtlHopSample,
    WachtlIngestBatch,
    WachtlNotification,
    WachtlPathRun,
    WachtlProbe,
    WachtlRecipient,
    WachtlReport,
    WachtlRtpRun,
    WachtlSample,
    WachtlSite,
)
from app.models.wan import WanResult, WanTarget

__all__ = [
    "AppSetting",
    "AuditLog",
    "Capture",
    "CaptureJob",
    "DiagnosticPreset",
    "DiagnosticRun",
    "FaultRun",
    "GeoipCache",
    "HealthCheckResult",
    "HealthProbe",
    "IperfResult",
    "MtuTest",
    "PingAggregate",
    "PingJob",
    "PingSample",
    "RemoteProbe",
    "Report",
    "RetransmissionTarget",
    "RetransmissionTargetConfig",
    "RetransmissionTest",
    "RetransmissionTimelinePoint",
    "SpeedtestResult",
    "Traceroute",
    "TracerouteHop",
    "TracerouteTarget",
    "User",
    "VoipServer",
    "VoipTest",
    "WachtlAlertState",
    "WachtlBandwidthRun",
    "WachtlCheck",
    "WachtlCommand",
    "WachtlEnrollToken",
    "WachtlEvent",
    "WachtlFinding",
    "WachtlHopSample",
    "WachtlIngestBatch",
    "WachtlNotification",
    "WachtlPathRun",
    "WachtlProbe",
    "WachtlRecipient",
    "WachtlReport",
    "WachtlRtpRun",
    "WachtlSample",
    "WachtlSite",
    "WanResult",
    "WanTarget",
]
