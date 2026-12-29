"""
报价系统 Pydantic 模型
"""
from typing import Any, Dict, List, Optional, Literal
from pydantic import BaseModel, Field

DEFAULT_QUOTE_NOTICE_TEXT = "\u672c\u62a5\u4ef7\u4e0d\u542b\u7a0e\u5de5\u5382\u7ed3\u7b97\u4ef7\uff0c\u542b\u6728\u7bb1\u3002"


# ===================== 配件模型 =====================
class AccessoryCreate(BaseModel):
    """新增/更新配件"""
    name: str
    category: str = ""
    model: str = ""
    keywords: str = ""
    unit: str = "m2"
    unitPrice: float = 0.0
    remark: str = ""
    priceType: str = ""
    priceMode: str = ""
    frontStyle: str = ""
    backStyle: str = ""


class AccessoryResponse(BaseModel):
    """配件响应"""
    id: int
    name: str
    category: str = ""
    model: str = ""
    keywords: str = ""
    unit: str = "m2"
    unitPrice: float = 0.0
    remark: str = ""
    priceType: str = ""
    priceMode: str = ""
    frontStyle: str = ""
    backStyle: str = ""
    active: int = 1


class AccessoryImport(BaseModel):
    """批量导入配件"""
    accessories: List[AccessoryCreate]


# ===================== 报价单模型 =====================
class QuoteItemRequest(BaseModel):
    """报价明细行"""
    accessoryId: Optional[int] = None
    pricingRole: Literal["", "mainDoor", "extraTrim", "frameTrim"] = ""
    category: str = ""
    productName: str
    width: Optional[float] = None
    height: Optional[float] = None
    quantity: Optional[float] = None
    openDirection: str = ""
    unit: str = "m2"
    unitPrice: float = 0.0


class QuoteDoorGroupRequest(BaseModel):
    """同一报价单中的一樘门及其配件"""
    groupName: str = ""
    doorQuantity: int = Field(default=1, ge=1, strict=True)
    taskId: str = ""
    pricingMode: str = "outerArea"
    trimUnitPrice: float = 0.0
    extraTrimFactor: float = Field(default=0.7, ge=0, allow_inf_nan=False)
    items: List[QuoteItemRequest] = Field(default_factory=list)


class QuoteCreate(BaseModel):
    """创建报价单"""
    customerName: str
    projectName: str = ""
    quoteDate: str
    noticeText: str = DEFAULT_QUOTE_NOTICE_TEXT
    items: List[QuoteItemRequest] = Field(default_factory=list)
    doorGroups: List[QuoteDoorGroupRequest] = Field(default_factory=list)


class QuoteItemResponse(BaseModel):
    """报价明细响应"""
    id: int
    pricingRole: Literal["", "mainDoor", "extraTrim", "frameTrim"] = ""
    accessoryId: Optional[int] = None
    category: str = ""
    productName: str
    width: Optional[float] = None
    height: Optional[float] = None
    quantity: Optional[float] = None
    openDirection: str = ""
    unit: str = "m2"
    unitPrice: float = 0.0
    rowOrder: int


class QuoteDoorGroupResponse(BaseModel):
    """报价单门组响应"""
    groupName: str = ""
    doorQuantity: int = Field(default=1, ge=1, strict=True)
    taskId: str = ""
    pricingMode: str = "outerArea"
    trimUnitPrice: float = 0.0
    extraTrimFactor: float = Field(default=0.7, ge=0, allow_inf_nan=False)
    items: List[QuoteItemResponse] = Field(default_factory=list)


class QuoteResponse(BaseModel):
    """报价单响应"""
    id: int
    customerName: str
    projectName: str = ""
    quoteDate: str
    noticeText: str = DEFAULT_QUOTE_NOTICE_TEXT
    createdAt: str = ""
    updatedAt: str = ""
    items: List[QuoteItemResponse] = Field(default_factory=list)
    doorGroups: List[QuoteDoorGroupResponse] = Field(default_factory=list)


class QuoteListResponse(BaseModel):
    """报价单列表"""
    quotes: List[QuoteResponse]
    total: int


class QuoteMemoryItem(BaseModel):
    """需要记忆到配件库的报价行"""
    accessoryId: Optional[int] = None
    category: str = ""
    productName: str = ""
    unit: str = ""
    unitPrice: float = 0.0


class QuoteMemoryRequest(BaseModel):
    """批量记忆报价行"""
    items: List[QuoteMemoryItem] = Field(default_factory=list)


# ===================== AI 配置模型 =====================
class AiConfigUpdate(BaseModel):
    """更新 AI 配置"""
    weixinMode: Literal["inherit", "custom"] = "inherit"
    weixinBaseUrl: str = ""
    weixinEndpointPath: str = "/chat/completions"
    weixinModel: str = ""
    weixinKey: str = ""
    weixinUseChatKey: bool = False
    weixinThinking: Literal["auto", "enabled", "disabled"] = "auto"
    weixinRenderId: str = ""
    baseUrl: str = ""
    endpointPath: str = "/chat/completions"
    apiKey: str = ""
    visionBaseUrl: str = ""
    visionEndpointPath: str = "/chat/completions"
    visionModel: str = ""
    visionKey: str = ""
    visionUseChatKey: bool = False
    speechUseChatKey: bool = False
    speechUrl: str = ""
    speechModel: str = ""
    speechKey: str = ""
    model: str = ""
    prompt: str = ""


class AiConfigResponse(BaseModel):
    """AI 配置响应"""
    weixinMode: Literal["inherit", "custom"] = "inherit"
    weixinBaseUrl: str = ""
    weixinEndpointPath: str = "/chat/completions"
    weixinModel: str = ""
    hasWeixinKey: bool = False
    weixinThinking: Literal["auto", "enabled", "disabled"] = "auto"
    weixinRenderId: str = ""
    id: int = 1
    baseUrl: str = ""
    endpointPath: str = "/chat/completions"
    hasApiKey: bool = False
    visionBaseUrl: str = ""
    visionEndpointPath: str = "/chat/completions"
    visionModel: str = ""
    hasVisionKey: bool = False
    speechUrl: str = ""
    speechModel: str = ""
    hasSpeechKey: bool = False
    model: str = ""
    prompt: str = ""
    updatedAt: str = ""


# ===================== 图纸分析模型 =====================
class AnalysisItem(BaseModel):
    """AI 识别出的明细项"""
    productName: str = ""
    width: Optional[float] = None
    height: Optional[float] = None
    openDirection: str = ""
    unit: str = "m2"
    unitPrice: Optional[float] = None


class AnalysisResult(BaseModel):
    """AI 识别结果"""
    customerName: str = ""
    projectName: str = ""
    outerWidth: Optional[float] = None
    outerHeight: Optional[float] = None
    openDirection: str = ""
    items: List[AnalysisItem] = []
    accessories: List[str] = []
    notes: str = ""


class DrawingAnalysisResponse(BaseModel):
    """图纸分析完整响应"""
    uploadId: int
    filename: str
    analysis: AnalysisResult
    rawPreview: str = ""
