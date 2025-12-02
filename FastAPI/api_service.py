import logging
import httpx
from io import BytesIO
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Dict, Any, Optional, List, Callable
import json
from pathlib import Path
import time

app = FastAPI(title="Dify应用特定工作流服务")


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 配置日志
logger = logging.getLogger("api_service")
logger.setLevel(logging.INFO)
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(lineno)d - %(message)s')
console_handler.setFormatter(formatter)
logger.addHandler(console_handler)

# ------------------------------
# 文件类型映射配置
# ------------------------------
FILE_TYPE_MAPPINGS = {
    # 文档类型
    'document': {
        'txt', 'md', 'markdown', 'pdf', 'html',
        'xlsx', 'xls', 'docx', 'csv', 'eml',
        'msg', 'pptx', 'ppt', 'xml', 'epub'
    },
    # 图片类型
    'image': {
        'jpg', 'jpeg', 'png', 'gif', 'webp', 'svg'
    },
    # 音频类型
    'audio': {
        'mp3', 'm4a', 'wav', 'webm', 'amr'
    },
    # 视频类型
    'video': {
        'mp4', 'mov', 'mpeg', 'mpga'
    }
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
            # 生成默认配置文件
            default_config = {
                "dify": {
                    "base_url": "http://127.0.0.1",  # Dify服务基础地址
                    "身份证识别": "app-ZRWsQvDAG8jProSJ65ownbEc",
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
    workflow_result: Optional[Dict[str, Any]] = None  # 工作流执行结果


# ------------------------------
# 工具函数：获取文件类型
# ------------------------------
def get_document_type(filename: str) -> str:
    """
    根据文件名确定文件类型，返回对应的分类
    支持：document, image, audio, video, custom
    """
    # 获取文件扩展名（小写）
    if "." not in filename:
        return "custom"  # 无扩展名的文件视为自定义类型

    file_ext = filename.split(".")[-1].lower()

    # 检查是否匹配已知类型
    for category, extensions in FILE_TYPE_MAPPINGS.items():
        if file_ext in extensions:
            return category

    # 所有已知类型都不匹配时返回custom
    return "custom"


# ------------------------------
# 工作流参数构建器 - 策略模式实现扩展性
# ------------------------------
class WorkflowParamsBuilder:
    """工作流参数构建器基类，使用策略模式支持不同应用的参数构建"""

    @staticmethod
    def build_params(app_name: str, files_info: List[Dict[str, str]],
                     form_params: Dict[str, Any]) -> Dict[str, Any]:
        """
        构建工作流参数

        :param app_name: 应用名称
        :param files_info: 上传文件信息列表
        :param form_params: 表单中的其他参数
        :return: 构建好的工作流参数
        """
        # 根据应用名称选择对应的参数构建策略
        builders = {
            "身份证识别": WorkflowParamsBuilder.build_id_card_params,
            "营业执照识别": WorkflowParamsBuilder.build_business_license_params,
            "图片分辨率识别": WorkflowParamsBuilder.build_image_resolution_params,
            "合同识别": WorkflowParamsBuilder.build_contract_recognition_params,
            "银行流水表头提取": WorkflowParamsBuilder.build_bank_statement_params,
            "客户平台附件检测": WorkflowParamsBuilder.build_attachment_check_params
        }

        # 获取对应构建器，默认使用基础构建器
        builder = builders.get(app_name, WorkflowParamsBuilder.build_base_params)
        return builder(files_info, form_params)

    @staticmethod
    def build_base_params(files_info: List[Dict[str, str]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        """基础参数构建器，适用于大多数应用"""
        params = {"inputs": {}}

        # 添加文件参数（只有上传了文件才添加files字段）
        if files_info and len(files_info) > 0:
            params["inputs"]["files"] = [
                {
                    "transfer_method": "local_file",
                    "upload_file_id": file["upload_file_id"],
                    "type": file["type"]  # 使用精确判断的文件类型
                } for file in files_info
            ]

        return params

    @staticmethod
    def build_id_card_params(files_info: List[Dict[str, str]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        """身份证识别应用参数构建器"""
        # 先获取基础参数
        params = WorkflowParamsBuilder.build_base_params(files_info, form_params)

        # 添加身份证识别特有的参数
        params["inputs"]["name_input"] = form_params.get("name_input", "")
        params["inputs"]["id_input"] = form_params.get("id_input", "")

        return params

    @staticmethod
    def build_business_license_params(files_info: List[Dict[str, str]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        """营业执照识别应用参数构建器"""
        params = WorkflowParamsBuilder.build_base_params(files_info, form_params)

        # 添加营业执照特有的参数（示例）
        params["inputs"]["enterprise_name"] = form_params.get("enterprise_name", "")
        params["inputs"]["license_number"] = form_params.get("license_number", "")

        return params

    @staticmethod
    def build_image_resolution_params(files_info: List[Dict[str, str]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        """图片分辨率识别应用参数构建器"""
        params = WorkflowParamsBuilder.build_base_params(files_info, form_params)

        # 添加图片分辨率特有的参数（示例）
        params["inputs"]["required_resolution"] = form_params.get("required_resolution", "1920x1080")

        return params

    @staticmethod
    def build_contract_recognition_params(files_info: List[Dict[str, str]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        """合同识别应用参数构建器 - 使用单个file参数而不是files数组"""
        params = {"inputs": {}}

        # 合同识别使用单个file参数（注意：不是files数组）
        if files_info and len(files_info) > 0:
            # 只取第一个文件
            first_file = files_info[0]
            params["inputs"]["file"] = {
                "transfer_method": "local_file",
                "upload_file_id": first_file["upload_file_id"],
                "type": first_file["type"]
            }

        # 添加合同识别特有的参数
        params["inputs"]["bank_type"] = form_params.get("bank_type", "")
        params["inputs"]["loan_contract_no"] = form_params.get("loan_contract_no", "")
        params["inputs"]["loan_amount_input"] = form_params.get("loan_amount_input", "")
        params["inputs"]["loan_start_date"] = form_params.get("loan_start_date", "")
        params["inputs"]["loan_end_date"] = form_params.get("loan_end_date", "")
        params["inputs"]["applied_loan_term"] = form_params.get("applied_loan_term", "")
        params["inputs"]["contract_name"] = form_params.get("contract_name", "")

        return params

    @staticmethod
    def build_bank_statement_params(files_info: List[Dict[str, str]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        """银行流水表头提取应用参数构建器 - 使用单个file参数"""
        params = {"inputs": {}}

        # 银行流水表头提取使用单个file参数
        if files_info and len(files_info) > 0:
            # 只取第一个文件
            first_file = files_info[0]
            params["inputs"]["file"] = {
                "transfer_method": "local_file",
                "upload_file_id": first_file["upload_file_id"],
                "type": first_file["type"]
            }

        return params

    @staticmethod
    def build_attachment_check_params(files_info: List[Dict[str, str]], form_params: Dict[str, Any]) -> Dict[str, Any]:
        """客户平台附件检测应用参数构建器 - 使用单个file参数"""
        params = {"inputs": {}}

        # 客户平台附件检测使用单个file参数
        if files_info and len(files_info) > 0:
            # 只取第一个文件
            first_file = files_info[0]
            params["inputs"]["file"] = {
                "transfer_method": "local_file",
                "upload_file_id": first_file["upload_file_id"],
                "type": first_file["type"]
            }

        return params

def guess_mime(filename: str, default="application/octet-stream") -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    mapping = {
        "jpg": "image/jpeg", "jpeg": "image/jpeg", "jfif": "image/jpeg",
        "png": "image/png", "gif": "image/gif", "webp": "image/webp",
        "bmp": "image/bmp", "tif": "image/tiff", "tiff": "image/tiff",
        "svg": "image/svg+xml", "ico": "image/x-icon", "pdf": "application/pdf"
    }
    return mapping.get(ext, default)
# ------------------------------
# Dify文件上传工具函数
# ------------------------------
async def upload_single_file(base_url: str, api_key: str, file_content: bytes,
                             filename: str, user_id: str) -> str:
    """上传单个文件到Dify并获取file_id"""
    url = f"{base_url}/v1/files/upload"

    files = {
        "file": (filename, BytesIO(file_content), guess_mime(filename))
    }
    data = {
        "user": user_id
    }

    # 设置较长的超时时间以支持大文件上传（2分钟）
    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            files=files,
            data=data
        )

    if response.status_code not in [200, 201]:
        raise HTTPException(
            status_code=response.status_code,
            detail=f"文件上传失败 ({filename}): {response.text}"
        )

    result = response.json()
    if "id" not in result:
        raise HTTPException(
            status_code=500,
            detail=f"文件上传返回结果不包含file_id ({filename})"
        )

    return result["id"]


# ------------------------------
# 批量上传文件并获取所有file_id
# ------------------------------
async def upload_multiple_files(base_url: str, api_key: str,
                                files: List[UploadFile], user_id: str) -> List[Dict[str, str]]:
    """批量上传文件，逐个处理并返回包含file_id和文件信息的列表"""
    upload_results = []

    for file in files:
        # 读取文件内容
        file_content = await file.read()

        # 根据文件名获取精确的文件类型分类
        document_type = get_document_type(file.filename)

        # 上传单个文件
        file_id = await upload_single_file(
            base_url=base_url,
            api_key=api_key,
            file_content=file_content,
            filename=file.filename,
            user_id=user_id
        )

        # 记录结果
        upload_results.append({
            "filename": file.filename,
            "content_type": file.content_type,
            "upload_file_id": file_id,
            "type": document_type  # 使用分类后的类型
        })

        # 关闭文件
        await file.close()

    return upload_results


# ------------------------------
# Dify工作流执行工具函数
# ------------------------------
async def run_dify_workflow(base_url: str, api_key: str, user_id: str,
                            app_name: str, files_info: List[Dict[str, str]],
                            form_params: Dict[str, Any],
                            response_mode: str = "blocking") -> Dict[str, Any]:
    """调用Dify工作流API执行工作流，根据应用名称使用不同参数"""
    url = f"{base_url}/v1/workflows/run"

    # 使用参数构建器构建适合当前应用的参数
    payload = WorkflowParamsBuilder.build_params(
        app_name=app_name,
        files_info=files_info,
        form_params=form_params
    )

    # 添加通用参数
    payload["response_mode"] = response_mode
    payload["user"] = user_id

    logger.info(f"为应用 {app_name} 构建的工作流参数: {json.dumps(payload, ensure_ascii=False)}")

    # 设置较长的超时时间以支持复杂的AI识别任务（5分钟）
    request_start = time.time()
    logger.info(f"发送工作流请求到: {url}")
    
    async with httpx.AsyncClient(timeout=300.0) as client:
        response = await client.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            },
            json=payload
        )
    
    request_time = time.time() - request_start
    logger.info(f"Dify API响应耗时: {request_time:.2f}秒")
    logger.info(f"Dify响应状态码: {response.status_code}")
    logger.info(f"Dify响应内容: {response.text[:500]}")  # 只记录前500字符
    if response.status_code not in [200, 201]:
        raise HTTPException(
            status_code=response.status_code,
            detail=f"Dify工作流执行失败: {response.text}"
        )

    return response.json()


# ------------------------------
# 各平台处理逻辑
# ------------------------------
async def handle_dify(app_name: str, params: Optional[Dict[str, Any]], api_key: str,
                      base_url: str, files: Optional[List[UploadFile]] = None) -> ServiceResponse:
    """处理dify平台的请求：支持应用特定参数"""
    result = {
        "action": f"dify_{app_name}",
        "api_key_used": f"***{api_key[-4:]}",
        "params": params,
        "base_url_used": base_url
    }
    workflow_result = None
    files_info = None

    # 提取参数
    user_id = params.get("user_id", "default_user") if params else "default_user"
    response_mode = params.get("response_mode", "streaming") if params else "streaming"
    # 提取应用特定参数（除了系统参数之外的所有参数）
    form_params = {k: v for k, v in params.items() if
                   k not in ["user_id", "response_mode", "file_info"]} if params else {}

    try:
        # 1. 如果有文件，批量上传并获取所有file_id
        if files and len(files) > 0:
            upload_start = time.time()
            files_info = await upload_multiple_files(
                base_url=base_url,
                api_key=api_key,
                files=files,
                user_id=user_id
            )
            upload_time = time.time() - upload_start
            logger.info(f"文件上传耗时: {upload_time:.2f}秒")
            
            result["files_uploaded"] = len(files_info)
            result["uploaded_files"] = [
                {"filename": f["filename"], "upload_file_id": f["upload_file_id"], "type": f["type"]}
                for f in files_info
            ]
            result["upload_status"] = "所有文件上传成功"
            result["upload_time_seconds"] = round(upload_time, 2)

        # 2. 执行工作流（传递应用名称用于构建特定参数）
        workflow_start = time.time()
        logger.info(f"开始执行工作流: {app_name}")
        
        workflow_result = await run_dify_workflow(
            base_url=base_url,
            api_key=api_key,
            user_id=user_id,
            app_name=app_name,
            files_info=files_info,
            form_params=form_params,
            response_mode=response_mode
        )
        
        workflow_time = time.time() - workflow_start
        logger.info(f"工作流执行耗时: {workflow_time:.2f}秒")
        
        result["workflow_status"] = "工作流执行成功"
        result["workflow_time_seconds"] = round(workflow_time, 2)

    except Exception as e:
        logger.error(f"处理请求时发生异常: {str(e)}", exc_info=True)  # 打印完整堆栈
        raise HTTPException(status_code=500, detail=f"处理失败: {str(e)}")

    return ServiceResponse(
        service="dify",
        app=app_name,
        message=f"dify平台{app_name}处理完成",
        result=result,
        workflow_result=workflow_result
    )


def handle_maxkb(app_name: str, params: Optional[Dict[str, Any]], api_key: str) -> ServiceResponse:
    """处理maxkb平台的请求"""
    result = {
        "action": f"maxkb_{app_name}",
        "api_key_used": f"***{api_key[-4:]}",
        "params": params,
        "result": f"{app_name}处理完成"
    }

    return ServiceResponse(
        service="maxkb",
        app=app_name,
        message=f"maxkb平台{app_name}处理成功",
        result=result
    )


def handle_ragflow(app_name: str, params: Optional[Dict[str, Any]], api_key: str) -> ServiceResponse:
    """处理ragflow平台的请求"""
    result = {
        "action": f"ragflow_{app_name}",
        "api_key_used": f"***{api_key[-4:]}",
        "params": params,
        "result": f"{app_name}处理完成"
    }

    return ServiceResponse(
        service="ragflow",
        app=app_name,
        message=f"ragflow平台{app_name}处理成功",
        result=result
    )


# 平台处理映射表
PLATFORM_HANDLERS = {
    "dify": handle_dify,
    "maxkb": handle_maxkb,
    "ragflow": handle_ragflow
}

# 支持的应用列表
SUPPORTED_APPS = ["身份证识别", "营业执照识别", "图片分辨率识别", "合同识别", "银行流水表头提取", "客户平台附件检测"]

# 需要强制上传文件的应用列表
APPS_REQUIRE_FILES = ["身份证识别", "营业执照识别", "合同识别", "银行流水表头提取", "客户平台附件检测"]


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
    - 身份证识别应用会自动包含files数组、name_input和id_input参数
    """
    # 解析JSON参数
    parsed_params = json.loads(params) if params else None

    # 1. 验证平台是否支持
    if service_name not in PLATFORM_HANDLERS:
        supported_platforms = list(PLATFORM_HANDLERS.keys())
        raise HTTPException(
            status_code=400,
            detail=f"不支持的平台: {service_name}，支持的平台有: {supported_platforms}"
        )

    # 2. 验证应用是否支持
    if app_name not in SUPPORTED_APPS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的应用: {app_name}，支持的应用有: {SUPPORTED_APPS}"
        )
    
    # 3. 验证文件是否必需
    if app_name in APPS_REQUIRE_FILES:
        if not files or len(files) == 0:
            raise HTTPException(
                status_code=400,
                detail=f"{app_name}应用需要上传文件，请至少上传一个文件"
            )
    
    logger.info(f"处理服务请求: {service_name} {app_name}，文件数量: {len(files) if files else 0}")

    # 4. 获取对应服务和应用的API密钥
    try:
        target_api_key = api_key_config.get_api_key(
            service_name=service_name,
            app_name=app_name
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 5. 调用对应的平台处理函数
    try:
        if service_name == "dify":
            # Dify需要额外传递base_url和文件列表
            base_url = api_key_config.get_base_url(service_name)
            return await PLATFORM_HANDLERS[service_name](
                app_name,
                parsed_params,
                target_api_key,
                base_url,
                files  # 传递多文件列表
            )
        else:
            # 其他平台沿用原有参数
            return PLATFORM_HANDLERS[service_name](
                app_name,
                parsed_params,
                target_api_key
            )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"{service_name}平台处理{app_name}时发生错误: {str(e)}"
        )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("api_service:app", host="0.0.0.0", port=9001, reload=True,http="h11")
