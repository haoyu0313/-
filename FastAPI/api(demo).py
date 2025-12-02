# -*- coding: utf-8 -*-
import logging
import json
from io import BytesIO
from pathlib import Path
from typing import Dict, Any, Optional, List

import httpx
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

app = FastAPI(title="Dify应用特定工作流服务")

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Logger
logger = logging.getLogger("api_service")
logger.setLevel(logging.INFO)
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(lineno)d - %(message)s')
console_handler.setFormatter(formatter)
if not logger.handlers:
    logger.addHandler(console_handler)

# ------------------------------
# 文件类型映射配置
# ------------------------------
FILE_TYPE_MAPPINGS = {
    'document': {'txt', 'md', 'markdown', 'pdf', 'html', 'xlsx', 'xls', 'docx', 'csv', 'eml', 'msg', 'pptx', 'ppt', 'xml', 'epub'},
    'image': {'jpg', 'jpeg', 'png', 'gif', 'webp', 'svg'},
    'audio': {'mp3', 'm4a', 'wav', 'webm', 'amr'},
    'video': {'mp4', 'mov', 'mpeg', 'mpga'}
}

# ------------------------------
# API密钥配置管理
# ------------------------------
class APIKeyConfig:
    """API密钥配置管理类"""

    def __init__(self, config_path: str = "api_keys.json"):
        self.config_path = Path(config_path)
        self._load_config()

    def _load_config(self):
        """从JSON文件加载配置"""
        if not self.config_path.exists():
            default_config = {
                "dify": {
                    "base_url": "http://172.16.111.61",
                    "身份证识别": "app-E7ikL5LuxC3rwqj4RR6EuQzL",
                    "营业执照识别": "",
                    "图片分辨率识别": ""
                },
                "maxkb": "maxkb_general_key",
                "ragflow": "ragflow_general_key"
            }
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(default_config, f, ensure_ascii=False, indent=2)

        with open(self.config_path, "r", encoding="utf-8") as f:
            self.config = json.load(f)

    def get_api_key(self, service_name: str, app_name: Optional[str] = None) -> str:
        """获取指定服务和应用的API密钥"""
        if service_name not in self.config:
            raise ValueError(f"未配置{service_name}的API密钥")

        if service_name == "dify":
            if not app_name or app_name not in self.config[service_name]:
                raise ValueError(f"未配置dify平台{app_name}应用的API密钥")
            return self.config[service_name][app_name]

        return self.config[service_name]

    def get_base_url(self, service_name: str) -> str:
        """获取平台的基础URL"""
        if service_name == "dify":
            return self.config.get("dify", {}).get("base_url", "http://127.0.0.1")
        return ""

# 初始化API密钥配置
api_key_config = APIKeyConfig()

# ------------------------------
# 数据模型定义
# ------------------------------
class ServiceResponse(BaseModel):
    status: str = "success"
    service: str
    app: str
    message: str
    result: Optional[Dict[str, Any]] = None
    workflow_result: Optional[Dict[str, Any]] = None

# ------------------------------
# 工具函数：获取文件类型
# ------------------------------
def get_document_type(filename: str) -> str:
    """根据文件名确定文件类型"""
    if "." not in filename:
        return "custom"
    file_ext = filename.split(".")[-1].lower()
    for category, extensions in FILE_TYPE_MAPPINGS.items():
        if file_ext in extensions:
            return category
    return "custom"

# ------------------------------
# 工作流参数构建器
# ------------------------------
class WorkflowParamsBuilder:
    """工作流参数构建器"""

    @staticmethod
    def build_params(app_name: str, files_info: Optional[List[Dict[str, str]]],
                     form_params: Dict[str, Any]) -> Dict[str, Any]:
        builders = {
            "身份证识别": WorkflowParamsBuilder.build_id_card_params,
            "营业执照识别": WorkflowParamsBuilder.build_business_license_params,
            "图片分辨率识别": WorkflowParamsBuilder.build_image_resolution_params
        }
        builder = builders.get(app_name, WorkflowParamsBuilder.build_base_params)
        return builder(files_info, form_params)

    @staticmethod
    def build_base_params(files_info: Optional[List[Dict[str, str]]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        params = {"inputs": {}}
        if files_info:
            params["inputs"]["files"] = [
                {
                    "transfer_method": "local_file",
                    "upload_file_id": f["upload_file_id"],
                    "type": f["type"]
                } for f in files_info
            ]
        return params

    @staticmethod
    def build_id_card_params(files_info: Optional[List[Dict[str, str]]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        params = WorkflowParamsBuilder.build_base_params(files_info, form_params)
        params["inputs"]["name_input"] = form_params.get("name_input", "")
        params["inputs"]["id_input"] = form_params.get("id_input", "")
        return params

    @staticmethod
    def build_business_license_params(files_info: Optional[List[Dict[str, str]]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        """营业执照识别：已对齐 enterprise_name / license_number"""
        params = WorkflowParamsBuilder.build_base_params(files_info, form_params)
        params["inputs"]["enterprise_name"] = form_params.get("enterprise_name", "")
        params["inputs"]["license_number"] = form_params.get("license_number", "")
        return params

    @staticmethod
    def build_image_resolution_params(files_info: Optional[List[Dict[str, str]]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        params = WorkflowParamsBuilder.build_base_params(files_info, form_params)
        params["inputs"]["required_resolution"] = form_params.get("required_resolution", "1920x1080")
        return params

# ------------------------------
# Dify文件上传
# ------------------------------
async def upload_single_file(base_url: str, api_key: str, file_content: bytes,
                             filename: str, user_id: str) -> str:
    url = f"{base_url}/v1/files/upload"
    files = {"file": (filename, BytesIO(file_content), "application/octet-stream")}
    data = {"user": user_id}

    async with httpx.AsyncClient() as client:
        response = await client.post(url, headers={"Authorization": f"Bearer {api_key}"}, files=files, data=data)

    if response.status_code not in [200, 201]:
        raise HTTPException(status_code=response.status_code, detail=f"文件上传失败 ({filename}): {response.text}")

    result = response.json()
    if "id" not in result:
        raise HTTPException(status_code=500, detail=f"文件上传返回结果不包含file_id ({filename})")
    return result["id"]

async def upload_multiple_files(base_url: str, api_key: str,
                                files: List[UploadFile], user_id: str) -> List[Dict[str, str]]:
    upload_results = []
    for file in files:
        file_content = await file.read()
        document_type = get_document_type(file.filename)
        file_id = await upload_single_file(base_url=base_url, api_key=api_key,
                                           file_content=file_content, filename=file.filename, user_id=user_id)
        upload_results.append({
            "filename": file.filename,
            "content_type": file.content_type,
            "upload_file_id": file_id,
            "type": document_type
        })
        await file.close()
    return upload_results

# ------------------------------
# Dify工作流执行
# ------------------------------
async def run_dify_workflow(base_url: str, api_key: str, user_id: str,
                            app_name: str, files_info: Optional[List[Dict[str, str]]],
                            form_params: Dict[str, Any],
                            response_mode: str = "blocking") -> Dict[str, Any]:
    url = f"{base_url}/v1/workflows/run"
    payload = WorkflowParamsBuilder.build_params(app_name=app_name, files_info=files_info, form_params=form_params)
    payload["response_mode"] = response_mode
    payload["user"] = user_id

    logger.info(f"为应用 {app_name} 构建的工作流参数: {json.dumps(payload, ensure_ascii=False)}")

    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(url, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, json=payload)

    logger.info(response.text)
    if response.status_code not in [200, 201]:
        raise HTTPException(status_code=response.status_code, detail=f"Dify工作流执行失败: {response.text}")
    return response.json()

# ------------------------------
# 平台处理逻辑
# ------------------------------
def _require(params: Dict[str, Any], fields: List[str]):
    """必填项校验：字段必须非空字符串"""
    missing = [f for f in fields if not (str(params.get(f, "")).strip())]
    if missing:
        raise HTTPException(status_code=400, detail=f"缺少必填参数: {', '.join(missing)}")

async def handle_dify(app_name: str, params: Optional[Dict[str, Any]], api_key: str,
                      base_url: str, files: Optional[List[UploadFile]] = None) -> ServiceResponse:
    result: Dict[str, Any] = {
        "action": f"dify_{app_name}",
        "api_key_used": f"***{api_key[-4:]}",
        "params": params,
        "base_url_used": base_url
    }
    workflow_result = None
    files_info = None

    user_id = params.get("user_id", "default_user") if params else "default_user"
    response_mode = params.get("response_mode", "streaming") if params else "streaming"
    form_params = {k: v for k, v in (params or {}).items() if k not in ["user_id", "response_mode", "file_info"]}

    # 当为营业执照识别时，做必填项校验
    if app_name == "营业执照识别":
        _require(form_params, ["enterprise_name", "license_number"])

    try:
        # 1) 批量上传文件（可选）
        if files and len(files) > 0:
            files_info = await upload_multiple_files(base_url=base_url, api_key=api_key, files=files, user_id=user_id)
            result["files_uploaded"] = len(files_info)
            result["uploaded_files"] = [{"filename": f["filename"], "upload_file_id": f["upload_file_id"], "type": f["type"]} for f in files_info]
            result["upload_status"] = "所有文件上传成功"

        # 2) 执行工作流
        workflow_result = await run_dify_workflow(
            base_url=base_url,
            api_key=api_key,
            user_id=user_id,
            app_name=app_name,
            files_info=files_info,
            form_params=form_params,
            response_mode=response_mode
        )
        result["workflow_status"] = "工作流执行成功"

    except Exception as e:
        logger.error(f"处理请求时发生异常: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"处理失败: {str(e)}")

    return ServiceResponse(service="dify", app=app_name, message=f"dify平台{app_name}处理完成", result=result, workflow_result=workflow_result)

def handle_maxkb(app_name: str, params: Optional[Dict[str, Any]], api_key: str) -> ServiceResponse:
    result = {"action": f"maxkb_{app_name}", "api_key_used": f"***{api_key[-4:]}", "params": params, "result": f"{app_name}处理完成"}
    return ServiceResponse(service="maxkb", app=app_name, message=f"maxkb平台{app_name}处理成功", result=result)

def handle_ragflow(app_name: str, params: Optional[Dict[str, Any]], api_key: str) -> ServiceResponse:
    result = {"action": f"ragflow_{app_name}", "api_key_used": f"***{api_key[-4:]}", "params": params, "result": f"{app_name}处理完成"}
    return ServiceResponse(service="ragflow", app=app_name, message=f"ragflow平台{app_name}处理成功", result=result)

PLATFORM_HANDLERS = {
    "dify": handle_dify,
    "maxkb": handle_maxkb,
    "ragflow": handle_ragflow
}

SUPPORTED_APPS = ["身份证识别", "营业执照识别", "图片分辨率识别"]

@app.post("/api/process", response_model=ServiceResponse, tags=["服务处理"])
async def process_service(
    service_name: str = Form(..., description="平台名称：dify、maxkb、ragflow"),
    app_name: str = Form(..., description="应用名称：身份证识别等"),
    params: Optional[str] = Form(None, description="JSON格式的业务参数，包含user_id、应用特定参数等"),
    files: List[UploadFile] = File(default=None, description="上传的多个文件（可选）")
):
    """
    处理服务请求：
    - 对Dify平台：根据不同应用自动构建特定工作流参数
    - 营业执照识别：校验 enterprise_name / license_number
    """
    parsed_params = json.loads(params) if params else None

    if service_name not in PLATFORM_HANDLERS:
        raise HTTPException(status_code=400, detail=f"不支持的平台: {service_name}，支持的平台有: {list(PLATFORM_HANDLERS.keys())}")

    if app_name not in SUPPORTED_APPS:
        raise HTTPException(status_code=400, detail=f"不支持的应用: {app_name}，支持的应用有: {SUPPORTED_APPS}")

    logger.info(f"处理服务请求: {service_name} {app_name}，文件数量: {len(files) if files else 0}")

    try:
        target_api_key = api_key_config.get_api_key(service_name=service_name, app_name=app_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    try:
        if service_name == "dify":
            base_url = api_key_config.get_base_url(service_name)
            return await PLATFORM_HANDLERS[service_name](app_name, parsed_params, target_api_key, base_url, files)
        else:
            return PLATFORM_HANDLERS[service_name](app_name, parsed_params, target_api_key)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"{service_name}平台处理{app_name}时发生错误: {str(e)}")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api_service:app", host="0.0.0.0", port=9001, reload=True)
