"""File backend: read-only and write-probe support for InoTouchPad ``.hmiproj`` files.

This package owns the native encrypted-SQLite implementation.  The historical
``itpeasy.hmiproj`` package is kept as a compatibility shim that re-exports the
same objects; new code should import from ``itpeasy.backend.file``.

Public surface::

    NativeSqliteCodec    - vendor 32-bit sqlite3.dll bridge
    HmiprojCodecError    - bridge / DLL / environment failures
    HmiprojSafetyError   - rejected write targets
    HmiprojInfo          - read-only project summary
    ScreenKind           - screen category (normal/popup/template/...)
    ScreenRecord         - ScreenList row with folder category and visibility
    WriteProbeResult     - outcome of a non-destructive copy probe
    HmiprojProject       - screen/widget model plus duplicate-screen writes
    HmiprojHeader        - decoded clear header (no DLL required)
"""

from __future__ import annotations

from .assets import (
    HmiprojAssetError,
    stage_project_images,
)
from .codec import (
    PROTECTED_WRITE_DIRS,
    HmiprojCodecError,
    HmiprojKeyMissingError,
    HmiprojSafetyError,
    NativeSqliteCodec,
    discover_default_base_project,
    discover_vendor_dirs,
    ensure_write_target_allowed,
    get_effective_protected_dirs,
    has_sqlite_key,
)
from .header import (
    HmiprojHeader,
    HmiprojHeaderError,
    is_encrypted,
    is_hmiproj_header,
    parse_header,
    read_file_header,
)
from .models import (
    DuplicateScreenResult,
    HmiprojInfo,
    RebuildResult,
    ScreenKind,
    ScreenRecord,
    WriteProbeResult,
)
from .alarms import (
    sync_alarm_class_i18n,
    write_alarm_classes,
    write_alarms,
)
from .eng_export import (
    EngineeringExportResult,
    export_alarm_classes,
    export_engineering_data,
    export_engineering_data_from_connection,
)
from .history import (
    AlarmLogSpec,
    DataLogSpec,
    HistoryWriteResult,
    HmiprojHistoryError,
    read_alarm_logs,
    read_data_logs,
    write_alarm_logs,
    write_data_logs,
    write_history_to_hmiproj,
)
from .i18n import (
    HmiprojI18nError,
    I18nAuditReport,
    I18nEntry,
    I18nUpdateResult,
    apply_i18n_to_hmiproj,
    apply_i18n_translations,
    audit_i18n_completeness,
    export_i18n_entries,
    export_i18n_from_hmiproj,
    resolve_lang_column,
)
from .mqtt import (
    HmiprojMqttError,
    MqttPublishTopicSpec,
    MqttSubscribeTopicSpec,
    MqttWriteResult,
    read_mqtt_config,
    write_mqtt_to_hmiproj,
    write_mqtt_topics,
)
from .recipes import (
    HmiprojRecipeError,
    RecipeElementSpec,
    RecipeRecordSpec,
    RecipeSpec,
    read_recipes,
    write_recipes,
    write_recipes_to_hmiproj,
)
from .scripts import (
    HmiprojScriptError,
    SchedulerRecord,
    ScriptRecord,
    ScriptWriteResult,
    read_schedulers,
    read_scripts,
    write_schedulers,
    write_scripts,
    write_scripts_to_hmiproj,
)
from .trends import (
    HmiprojTrendError,
    TrendChannelSpec,
    read_trends,
    write_trends,
    write_trends_to_hmiproj,
)
from .patch import (
    HmiprojPatchError,
    PatchAuditSummary,
    PatchOpResult,
    PatchResult,
    apply_hmiproj_patch,
    apply_patch_on_connection,
)
from .rebuild import (
    HmiprojRebuildError,
    UnsafeWidgetError,
    build_clear_screen_statements,
    compare_specs,
    format_screen_ref_args,
    rebuild_from_spec,
    screen_background_brush,
    shifted_pos,
)
from .serialize import (
    SerializeBridgeError,
    rewrite_widget_zvalue,
    widget_class_and_row_data,
    widget_class_name,
    widget_row_data,
)
from .project import (
    FOLDER_ID_TO_KIND,
    FOLDER_NAME_TO_KIND,
    KIND_TO_FOLDER_ID,
    SYSTEM_SCREEN_ID_START,
    TEMPLATE_ID_MAX,
    HmiprojProject,
    HmiprojProjectError,
    HmiprojWriteBatch,
    append_group_child_id,
    build_minimal_screen_data,
    classify_folder,
    next_positive_screen_list_id,
    next_template_screen_list_id,
    register_popup_preinit,
    rewrite_screen_property,
    rewrite_widget_position,
    screen_is_visible,
)

__all__ = [
    "FOLDER_ID_TO_KIND",
    "FOLDER_NAME_TO_KIND",
    "KIND_TO_FOLDER_ID",
    "PROTECTED_WRITE_DIRS",
    "SYSTEM_SCREEN_ID_START",
    "TEMPLATE_ID_MAX",
    "AlarmLogSpec",
    "DataLogSpec",
    "DuplicateScreenResult",
    "EngineeringExportResult",
    "HistoryWriteResult",
    "HmiprojAssetError",
    "HmiprojCodecError",
    "HmiprojHeader",
    "HmiprojHeaderError",
    "HmiprojHistoryError",
    "HmiprojI18nError",
    "HmiprojInfo",
    "HmiprojKeyMissingError",
    "HmiprojMqttError",
    "HmiprojPatchError",
    "HmiprojProject",
    "HmiprojProjectError",
    "HmiprojRecipeError",
    "HmiprojWriteBatch",
    "HmiprojRebuildError",
    "HmiprojSafetyError",
    "HmiprojScriptError",
    "HmiprojTrendError",
    "I18nAuditReport",
    "I18nEntry",
    "I18nUpdateResult",
    "MqttPublishTopicSpec",
    "MqttSubscribeTopicSpec",
    "MqttWriteResult",
    "NativeSqliteCodec",
    "PatchAuditSummary",
    "PatchOpResult",
    "PatchResult",
    "RebuildResult",
    "RecipeElementSpec",
    "RecipeRecordSpec",
    "RecipeSpec",
    "SchedulerRecord",
    "ScreenKind",
    "ScreenRecord",
    "ScriptRecord",
    "ScriptWriteResult",
    "SerializeBridgeError",
    "TrendChannelSpec",
    "UnsafeWidgetError",
    "WriteProbeResult",
    "append_group_child_id",
    "apply_hmiproj_patch",
    "apply_i18n_to_hmiproj",
    "apply_i18n_translations",
    "apply_patch_on_connection",
    "audit_i18n_completeness",
    "build_clear_screen_statements",
    "build_minimal_screen_data",
    "classify_folder",
    "compare_specs",
    "discover_default_base_project",
    "discover_vendor_dirs",
    "ensure_write_target_allowed",
    "export_alarm_classes",
    "export_engineering_data",
    "export_engineering_data_from_connection",
    "export_i18n_entries",
    "export_i18n_from_hmiproj",
    "format_screen_ref_args",
    "get_effective_protected_dirs",
    "has_sqlite_key",
    "is_encrypted",
    "is_hmiproj_header",
    "next_positive_screen_list_id",
    "next_template_screen_list_id",
    "parse_header",
    "read_alarm_logs",
    "read_data_logs",
    "read_file_header",
    "read_mqtt_config",
    "read_recipes",
    "read_schedulers",
    "read_scripts",
    "read_trends",
    "rebuild_from_spec",
    "register_popup_preinit",
    "resolve_lang_column",
    "rewrite_screen_property",
    "rewrite_widget_position",
    "rewrite_widget_zvalue",
    "screen_background_brush",
    "screen_is_visible",
    "shifted_pos",
    "stage_project_images",
    "sync_alarm_class_i18n",
    "widget_class_and_row_data",
    "widget_class_name",
    "widget_row_data",
    "write_alarm_classes",
    "write_alarm_logs",
    "write_alarms",
    "write_data_logs",
    "write_history_to_hmiproj",
    "write_mqtt_to_hmiproj",
    "write_mqtt_topics",
    "write_recipes",
    "write_recipes_to_hmiproj",
    "write_schedulers",
    "write_scripts",
    "write_scripts_to_hmiproj",
    "write_trends",
    "write_trends_to_hmiproj",
]