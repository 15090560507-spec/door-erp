"""
Pydantic 模型 - 请求/响应数据定义
"""
from typing import Any, Dict, List, Optional, Literal
from pydantic import BaseModel, Field, field_validator, model_validator
from cad_options import normalize_cad_options
from reference_pattern_models import ReferencePatternOptions


# ===================== 表单数据模型（生成 CAD 用） =====================
class DrawingInputOptions(ReferencePatternOptions):
    """Stored input options and reviewed reference geometry snapshots."""
    lock_core_height: float = Field(default=1050, gt=0, allow_inf_nan=False)
    frame_assembly: Literal['', '框套一体', '框套分体'] = ''
    installation_method: Literal['', '拉片安装', '膨胀螺丝安装'] = ''


def normalized_drawing_options(value):
    options = DrawingInputOptions.model_validate(value).model_dump(mode="json")
    for key in ("reference_patterns", "reference_pattern_jobs"):
        if key not in value:
            options.pop(key, None)
    return normalize_cad_options({**value, **options})


class CADRequest(DrawingInputOptions):
    """生成 CAD 图纸的请求参数，对应 Streamlit 表单所有字段"""
    dhdw: str = ""                      # 订货单位/客户
    gdmc: str = ""                      # 项目名称
    ddh: str = ""                       # 订单号
    sl: str = "1 樘"                    # 数量
    hhxd: str = "D"                     # 制单人
    dhrq: str = ""                      # 交期日期 "YYYY.MM.DD"
    # zzcl 保留为旧任务兼容字段；新表单分别保存材料与产品名称。
    zzcl: str = ""                       # 旧制作材料显示值
    material: str = "0.8mm"              # 材料/厚度，例如 0.8mm
    product_name: str = "不锈钢镀铜门"     # 产品名称（录入时必填）
    order_title: str = "浙江西州将军铜门订货单"  # 订货单抬头，对应 TT
    ys: str = ""                        # 颜色（必填）
    zmks: str = ""                      # 正面款式
    fmks: str = ""                      # 反面款式
    mshd: Optional[float] = None         # 门扇厚度（必填，支持自定义）
    qh: str = ""                        # 墙厚
    sel_bz: str = "全包"                # 包装方式
    door_type: str = "单门"             # 门型
    sel_kx: str = ""                    # 左右开向：左开/右开/左右开
    sel_nk: str = ""                    # 内外开向：内开/外开/内外开
    use_light_size: bool = False        # 是否使用见光尺寸
    mark_light_size: bool = False       # 是否在洞口输入时标注见光尺寸
    mark_light_width: Optional[bool] = None
    mark_light_height: Optional[bool] = None
    mark_inner_width: bool = False
    mark_inner_height: bool = False
    dw: int = 900                       # 洞口总宽
    dh: int = 2100                      # 洞口总高
    light_w: int = 0                    # 见光宽
    light_h: int = 0                    # 见光高
    mother_door_width: int = 600        # 母门单扇宽
    mid_door_width: int = 400           # 中门单扇宽
    mid_clear_width: Optional[float] = None  # 中门内空宽；缺失时兼容旧 mid_door_width
    sliding_overlap: int = 45           # 平移门中间活动扇左右重叠尺寸
    fw_left_str: str = "55/85"          # 左框宽 (小/大，按开向分配)
    fw_right_str: str = "55/62"         # 右框宽 (小/大，按开向分配)
    fw_top_str: str = "55/75"           # 上框宽 (小/大，按开向分配)
    frame_process: str = "新工艺"
    profile_settings: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    new_frame_settings: Dict[str, Any] = Field(default_factory=dict)
    old_frame_settings: Dict[str, Any] = Field(default_factory=dict)
    threshold_type: str = "高低槛"      # 下槛方案
    th_str: str = "55/75"               # 下槛高度 (低/高)
    pdk: str = "60"                     # 平底槛厚度
    has_dj: bool = False                # 吊脚
    dj_height: int = 0                  # 吊脚高度
    zmls: str = "标配拉手"              # 正面拉手
    fmls: str = "标配拉手"              # 反面拉手
    handle_size: str = ""               # 拉手尺寸，如 40*800
    st_val: str = ""                    # 锁体类型（录入时必填）
    fingerprint_lock: str = ""          # 指纹锁
    sel_hys: str = ""                   # 开启机构（字段名保留以兼容旧任务）
    hysl: str = "3个/扇"                # 配置数量（字段名保留以兼容旧任务）
    has_outer: bool = True              # 外包套
    has_outer_portal: bool = False      # 外门头门柱（与外包套互斥）
    has_outer_portal2: bool = False     # 外门头门柱2（门头位于两柱之间）
    has_outer_landscape: bool = False   # 外门套一门一景（与外包套、门头门柱互斥）
    has_inner: bool = False             # 内包套
    overlap: int = 20                   # 压框
    overlap_front: int = 20             # 正面包套压框
    overlap_back: int = 20              # 反面包套压框
    overlap_front_lr: Optional[int] = None  # 外包套左右压框；空值回退 overlap_front
    overlap_front_top: Optional[int] = None # 外包套上压框；空值回退 overlap_front
    overlap_back_lr: Optional[int] = None   # 内包套左右压框；空值回退 overlap_back
    overlap_back_top: Optional[int] = None  # 内包套上压框；空值回退 overlap_back
    trim_front_in: int = 160            # 外包套宽
    outer_portal_pillar_width: int = 160 # 外门柱宽度
    outer_portal_header_height: int = 220 # 外门头高度
    outer_portal2_pillar_width: int = 160 # 外门头门柱2门柱宽度
    outer_portal2_header_height: int = 220 # 外门头门柱2门头高度
    outer_portal2_lr_overlap: int = 20     # 外门头门柱2左右压框
    outer_portal2_top_overlap: int = 20    # 外门头门柱2上压框
    outer_landscape_left_width: float = 160  # 一门一景左景宽
    outer_landscape_right_width: float = 160 # 一门一景右景宽
    outer_landscape_top_height: float = 160  # 一门一景上景高
    outer_landscape_left_overlap: float = 20 # 一门一景左景压框
    outer_landscape_right_overlap: float = 20 # 一门一景右景压框
    outer_landscape_top_overlap: float = 20  # 一门一景上景压框
    trim_back_in: int = 140             # 内包套宽
    sel_qc: str = "无"                  # 气窗
    qc_shape: str = "矩形气窗"          # 气窗形状
    glass_spec: str = ""                # 玻璃规格
    is_arch_door: bool = False          # 圆弧门
    arch_spring_height: int = 1800      # 起弧高度
    is_integrated_door: bool = False    # 连体门
    integrated_panel_height: int = 300  # 连体门中间封板高度
    integrated_press_top_rail: int = 20 # 封板压框尺寸
    integrated_glass_bottom_rail: int = 20 # [兼容旧数据] 不再作为窗下框尺寸使用
    integrated_glass_height: int = 500  # 上方玻璃高度
    has_mm: bool = False                # 门楣
    has_pillar: bool = False            # 立柱
    qc_height: int = 400                # 气窗高
    qc_glass_style: str = "无线条"       # 矩形玻璃气窗线条样式
    mm_height: int = 200                # 门楣高
    pillar_width_str: str = "55/85"     # 立柱宽(小/大，按开向分配)
    sm: str = ""                        # 批注
    trim_style_outer: str = ""          # 外包套款式
    trim_style_inner: str = ""          # 内包套款式
    lock_side_offset: int = 0           # 兼容旧数据：旧锁边偏移量 (mm)
    panel_preset: str = ""              # 门板固定款式预设
    door_panel_style: str = "无造型"     # 门板样式
    back_panel_same_as_front: bool = False # 反面门板沿用正面；False 保持旧任务行为
    back_door_panel_style: str = "无造型"  # 反面门板样式
    child_door_panel_style: str = ""    # 子门/边扇门板样式，空=不单独绘制
    child_back_same_as_front: bool = False # 子门反面沿用子门正面；False 保持旧任务行为
    child_back_door_panel_style: str = "" # 子门/边扇反面门板样式
    panel_lock_offset_x: int = 180      # 锁边向合页边偏移 X
    panel_hinge_offset_y: int = 100     # 合页边向锁边偏移 Y
    panel_middle_offset_z: int = 180    # B 区域上下向中间偏移 Z
    panel_plus_offset_a: int = 350      # H+ 第一段上偏移 A
    panel_plus_offset_b: int = 100      # H+ 第二段上偏移 B
    panel_three_col_a: int = 180        # 三列式 A 锁边区域宽，0 表示自动
    panel_three_col_b: int = 0          # 三列式 B 中间区域宽，0 表示自动
    panel_three_col_c: int = 100        # 三列式 C 合页区域宽，0 表示自动
    panel_fill_a: str = ""              # A区填充
    panel_fill_b: str = ""              # B区填充
    panel_fill_c: str = ""              # C区填充
    panel_disc_radius: int = 120        # 圆盘造型半径
    panel_disc_style: Literal['圆形', '圆形牡丹花', '四叶草牡丹花'] = '圆形'
    panel_disc_center_height: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    panel_disc_outer_fill: Optional[str] = None
    panel_border_inset: int = 30        # 四边对角线条外边距
    panel_three_side_lock_offset: int = 150 # 三边对角线条锁边偏移
    panel_three_side_inset: int = 60    # 三边对角线条上下及合页边宽度
    panel_horizontal_a_height: int = 1000 # 两横/三横 A 区高度
    panel_horizontal_b_height: int = 300  # 三横 B 区高度
    panel_b2_glass_style: str = "无线条" # 正面 H/H+ B2 玻璃线条
    panel_b4_glass_style: str = "无线条" # 正面 H+ B4 玻璃线条
    back_panel_lock_offset_x: int = 180
    back_panel_hinge_offset_y: int = 100
    back_panel_middle_offset_z: int = 180
    back_panel_plus_offset_a: int = 350
    back_panel_plus_offset_b: int = 100
    back_panel_three_col_a: int = 180
    back_panel_three_col_b: int = 0
    back_panel_three_col_c: int = 100
    back_panel_fill_a: str = ""
    back_panel_fill_b: str = ""
    back_panel_fill_c: str = ""
    back_panel_disc_radius: int = 120
    back_panel_disc_style: Literal['圆形', '圆形牡丹花', '四叶草牡丹花'] = '圆形'
    back_panel_disc_center_height: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    back_panel_disc_outer_fill: Optional[str] = None
    back_panel_border_inset: int = 30
    back_panel_three_side_lock_offset: int = 150
    back_panel_three_side_inset: int = 60
    back_panel_horizontal_a_height: int = 1000
    back_panel_horizontal_b_height: int = 300
    back_panel_b2_glass_style: str = "无线条"
    back_panel_b4_glass_style: str = "无线条"
    child_panel_lock_offset_x: int = 180
    child_panel_hinge_offset_y: int = 100
    child_panel_middle_offset_z: int = 180
    child_panel_plus_offset_a: int = 350
    child_panel_plus_offset_b: int = 100
    child_panel_three_col_a: int = 180
    child_panel_three_col_b: int = 0
    child_panel_three_col_c: int = 100
    child_panel_fill_a: str = ""
    child_panel_fill_b: str = ""
    child_panel_fill_c: str = ""
    child_panel_disc_radius: int = 120
    child_panel_disc_style: Literal['圆形', '圆形牡丹花', '四叶草牡丹花'] = '圆形'
    child_panel_disc_center_height: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    child_panel_disc_outer_fill: Optional[str] = None
    child_panel_border_inset: int = 30
    child_panel_three_side_lock_offset: int = 150
    child_panel_three_side_inset: int = 60
    child_panel_horizontal_a_height: int = 1000
    child_panel_horizontal_b_height: int = 300
    child_panel_b2_glass_style: str = "无线条"
    child_panel_b4_glass_style: str = "无线条"
    child_glass_line_inset: int = 20
    child_glass_line_spacing: int = 20
    child_back_panel_lock_offset_x: int = 180
    child_back_panel_hinge_offset_y: int = 100
    child_back_panel_middle_offset_z: int = 180
    child_back_panel_plus_offset_a: int = 350
    child_back_panel_plus_offset_b: int = 100
    child_back_panel_three_col_a: int = 180
    child_back_panel_three_col_b: int = 0
    child_back_panel_three_col_c: int = 100
    child_back_panel_fill_a: str = ""
    child_back_panel_fill_b: str = ""
    child_back_panel_fill_c: str = ""
    child_back_panel_disc_radius: int = 120
    child_back_panel_disc_style: Literal['圆形', '圆形牡丹花', '四叶草牡丹花'] = '圆形'
    child_back_panel_disc_center_height: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    child_back_panel_disc_outer_fill: Optional[str] = None
    child_back_panel_border_inset: int = 30
    child_back_panel_three_side_lock_offset: int = 150
    child_back_panel_three_side_inset: int = 60
    child_back_panel_horizontal_a_height: int = 1000
    child_back_panel_horizontal_b_height: int = 300
    child_back_panel_b2_glass_style: str = "无线条"
    child_back_panel_b4_glass_style: str = "无线条"
    child_back_glass_line_inset: int = 20
    child_back_glass_line_spacing: int = 20
    glass_line_inset: int = 20          # 玻璃线条距区域边界
    glass_line_spacing: int = 20        # 双线及回纹间距
    back_glass_line_inset: int = 0      # 反面玻璃线条边距；0=沿用正面
    back_glass_line_spacing: int = 0    # 反面玻璃线条间距；0=沿用正面
    left_gap: int = 2                   # 左门缝
    right_gap: int = 2                  # 右门缝
    top_gap: int = 3                    # 上门缝
    bottom_gap: int = 5                 # 下门缝
    middle_gap: int = 2                 # 中缝
    enable_occlusion: bool = False      # 门板/门框/门套结构遮挡
    left_right_gap_str: str = "0/0"     # [兼容旧数据] 左右间隙
    top_bottom_gap_str: str = "0/0"     # [兼容旧数据] 上下间隙

    @model_validator(mode="before")
    @classmethod
    def normalize_options(cls, value):
        return normalize_cad_options(value) if isinstance(value, dict) else value

    @field_validator("mshd", mode="before")
    @classmethod
    def empty_thickness_is_none(cls, value):
        return None if value in ("", None) else value


# ===================== 用户相关模型 =====================
class LoginRequest(BaseModel):
    uid: str
    pwd: str


class LoginResponse(BaseModel):
    success: bool
    message: str = ""
    user: Optional[Dict[str, Any]] = None
    token: Optional[str] = None


class UserCreateRequest(BaseModel):
    uid: str
    pwd: str
    role: str
    name: str
    permissions: List[str] = Field(default_factory=list)


class ResetPasswordRequest(BaseModel):
    new_pwd: str


class UserDeleteRequest(BaseModel):
    uid: str


# ===================== 任务相关模型 =====================
class WeixinDraftSource(BaseModel):
    id: str = Field(pattern=r"^[a-f0-9]{24}$")
    turn: int = Field(ge=1)


class TaskCreateRequest(BaseModel):
    """创建新任务的请求"""
    params: Dict[str, Any]              # 表单数据（即 get_current_form_data 的结果）
    ref_text: str = ""                  # 沟通要求文字
    ref_images: List[str] = []          # 参考图片 base64 数组
    weixin: Optional[WeixinDraftSource] = None

    @field_validator('params')
    @classmethod
    def validate_drawing_input_options(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        return normalized_drawing_options(value)


class ChangeEntry(BaseModel):
    """单个字段变更记录"""
    field: str
    old: str = ""
    new: str = ""


class HistoryEntry(BaseModel):
    """单次修改记录"""
    modified_by: str
    modified_at: str
    changes: List[ChangeEntry] = []


class TaskUpdateRequest(BaseModel):
    """更新任务的请求"""
    status: Optional[str] = None
    params: Optional[Dict[str, Any]] = None
    drawing_img_b64: Optional[str] = None
    review_feedback: Optional[str] = None
    ref_text: Optional[str] = None
    ref_images: Optional[List[str]] = None
    quote_status: Optional[str] = None   # 未报价 / 已报价
    confirm_status: Optional[str] = None  # 未确认 / 已确认

    @field_validator('params')
    @classmethod
    def validate_drawing_input_options(cls, value: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if value is None:
            return None
        return normalized_drawing_options(value)


class TaskResponse(BaseModel):
    """任务响应"""
    id: str
    from_weixin: bool = False
    weixin_account: str = ""
    date: str
    created_at: Optional[str] = None
    approved_at: Optional[str] = None
    status: str
    customer: str
    project: str
    door_type: str
    size: str
    params: Dict[str, Any]
    ref_text: str = ""
    ref_images: List[str] = []
    drawing_img_b64: Optional[str] = None
    review_feedback: str = ""
    history: List[HistoryEntry] = []
    quote_status: str = "未报价"
    confirm_status: str = "未确认"


class TaskListResponse(BaseModel):
    tasks: List[TaskResponse]
    total: int
    status_counts: Dict[str, int] = {}
