DOMAIN = "legacycam"

CONF_NAME = "name"
CONF_IP = "ip"
CONF_ACCESS_TOKEN = "access_token"
CONF_SOURCE_CAMERA = "source_camera"
CONF_TUYA_ENTRY = "tuya_entry"
CONF_TUYA_UID = "tuya_uid"
CONF_VIDEO_PASSWORD = "video_password"
CONF_SNAPSHOT_INTERVAL = "snapshot_interval"
CONF_ROTATION = "rotation"
CONF_RECORDING_SPEED = "recording_speed"
ROTATIONS = ("0", "90", "180", "270")
RECORDING_SPEEDS = ("0.5x", "1x", "2x", "3x")
CONF_SHOW_TIMESTAMP = "show_timestamp"
CONF_RECORDING_SEGMENT_SECONDS = "recording_segment_seconds"
CONF_RESOLUTION_SCOPE = "resolution_scope"
RESOLUTION_SCOPES = ("none", "recording", "live", "both")
CONF_RECORDING_QUALITY_ENABLED = "recording_quality_enabled"
CONF_RECORDING_MAX_RESOLUTION = "recording_max_resolution"
CONF_RECORDING_TIMEOUT_ENABLED = "recording_timeout_enabled"
CONF_RECORDING_DURATION_HOURS = "recording_duration_hours"
CONF_RECORDING_RETENTION_HOURS = "recording_retention_hours"
CONF_RECORDING_PATH = "recording_path"
CONF_MOTION_TIMEOUT_ENABLED = "motion_timeout_enabled"
CONF_MOTION_DURATION_HOURS = "motion_duration_hours"
CONF_MOTION_THRESHOLD = "motion_threshold"
CONF_MOTION_SAMPLE_INTERVAL = "motion_sample_interval"
CONF_MOTION_FLASH_HOLD_SECONDS = "motion_flash_hold_seconds"

DEFAULT_NAME = "LegacyCam"
DEFAULT_PORT = 8080
DEFAULT_TIMEOUT = 5
DEFAULT_SNAPSHOT_INTERVAL = 1.0
UPDATE_INTERVAL_SECONDS = 30
DEFAULT_RECORDING_SEGMENT_SECONDS = 30
RECORDING_RESOLUTIONS = ["144p", "240p", "360p", "480p", "720p", "1080p", "1440p", "2160p"]
DEFAULT_RECORDING_MAX_RESOLUTION = "720p"
DEFAULT_RECORDING_DURATION_HOURS = 0
DEFAULT_RECORDING_RETENTION_HOURS = 2
DEFAULT_RECORDING_PATH = "legacycam/recordings"
LEGACY_RECORDING_PATH = "www/legacycam"
DEFAULT_MOTION_DURATION_HOURS = 0
DEFAULT_MOTION_THRESHOLD = 6
DEFAULT_MOTION_SAMPLE_INTERVAL = 1.0
DEFAULT_MOTION_FLASH_HOLD_SECONDS = 10

MANUFACTURER = "LegacyCam"
MODEL = "iOS Camera"

OVERLAYS = ("motion", "faces", "people")
DEFAULT_DETECTOR_URL = "http://legacycam-detector:8091/detect"


def resolution_scope(options):
    """Keep the original recording-only cap on entries created before scopes."""
    return options.get(
        CONF_RESOLUTION_SCOPE, "recording" if options.get(CONF_RECORDING_QUALITY_ENABLED) else "none"
    )
