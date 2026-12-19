"""docmind — 阿里云文档解析 SDK 调用：提交本地文件、轮询状态、分页取回版面块。"""

import functools
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from alibabacloud_credentials.client import Client as CredentialsClient
from alibabacloud_docmind_api20220711 import models as docmind_models
from alibabacloud_docmind_api20220711.client import Client as DocMindClient
from alibabacloud_tea_openapi import models as openapi_models
from alibabacloud_tea_util import models as util_models

ENDPOINT = "docmind-api.cn-hangzhou.aliyuncs.com"
SDK_PACKAGE = "alibabacloud-docmind-api20220711"
CREDENTIAL_ENV_VARS = ("ALIBABA_CLOUD_ACCESS_KEY_ID", "ALIBABA_CLOUD_ACCESS_KEY_SECRET")
LAYOUT_STEP = 200
POLL_INTERVAL_SECONDS = 5
POLL_TIMEOUT_SECONDS = 1800
READ_TIMEOUT_MS = 60000
CONNECT_TIMEOUT_MS = 20000
CALL_RETRIES = 4
RETRY_DELAY_SECONDS = 5
CHAIN_BASIC = "basic"
CHAIN_VLM = "vlm"
ConverterChain = Literal["basic", "vlm"]


class InputError(Exception):
    """输入或环境不满足（退出码 1）"""


class ConversionError(Exception):
    """接口错误 / 超时 / 重试耗尽（退出码 2）"""


@dataclass(frozen=True)
class DocmindResult:
    biz_id: str
    layouts: list[dict]


def _require_credentials() -> None:
    missing = [name for name in CREDENTIAL_ENV_VARS if not os.environ.get(name)]
    if missing:
        raise InputError(f"缺少环境变量: {', '.join(missing)}")


def _as_map(value) -> dict:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    return value.to_map() if hasattr(value, "to_map") else {}


def _api_data(response, action: str) -> dict:
    body = _as_map(response.body)
    data = body.get("Data")
    if not data:
        code = body.get("Code") or "UnknownError"
        raise ConversionError(
            f"{action} 失败: {code}: {body.get('Message') or '无错误信息'}"
        )
    return _as_map(data)


def _retry(call):
    last_error: Exception | None = None
    for _ in range(CALL_RETRIES):
        try:
            return call()
        except ConversionError:
            raise
        except Exception as exc:  # 网络抖动 / 读超时等 SDK 异常：重试
            last_error = exc
            time.sleep(RETRY_DELAY_SECONDS)
    raise ConversionError(
        f"接口调用重试 {CALL_RETRIES} 次仍失败: {type(last_error).__name__}: {str(last_error)[:200]}"
    )


def _build_client():
    config = openapi_models.Config(
        credential=CredentialsClient(),
        endpoint=ENDPOINT,
        read_timeout=READ_TIMEOUT_MS,
        connect_timeout=CONNECT_TIMEOUT_MS,
    )
    return DocMindClient(config)


def _submit(client, pdf_path: Path, chain: ConverterChain) -> str:
    def call():
        with pdf_path.open("rb") as fp:
            request = docmind_models.SubmitDocParserJobAdvanceRequest(
                file_url_object=fp, file_name=pdf_path.name
            )
            if chain == CHAIN_VLM:
                request.llm_enhancement = True
                request.enhancement_mode = "VLM"
            return client.submit_doc_parser_job_advance(
                request, util_models.RuntimeOptions()
            )

    data = _api_data(_retry(call), "SubmitDocParserJobAdvance")
    biz_id = data.get("Id")
    if not biz_id:
        raise ConversionError("SubmitDocParserJobAdvance 未返回业务单号")
    return biz_id


def _poll(client, biz_id: str) -> None:
    deadline = time.time() + POLL_TIMEOUT_SECONDS
    while True:
        response = _retry(
            functools.partial(
                client.query_doc_parser_status,
                docmind_models.QueryDocParserStatusRequest(id=biz_id),
            )
        )
        data = _api_data(response, "QueryDocParserStatus")
        status = str(data.get("Status", "")).lower()
        if status == "success":
            return
        if status == "fail":
            raise ConversionError("解析任务失败（status=fail）")
        if time.time() > deadline:
            raise ConversionError(
                f"等待解析超时（{POLL_TIMEOUT_SECONDS}s），biz_id={biz_id}"
            )
        time.sleep(POLL_INTERVAL_SECONDS)


def _fetch_layouts(client, biz_id: str) -> list[dict]:
    layouts: list[dict] = []
    start = 0
    while True:
        request = docmind_models.GetDocParserResultRequest(
            id=biz_id, layout_num=start, layout_step_size=LAYOUT_STEP
        )
        response = _retry(functools.partial(client.get_doc_parser_result, request))
        data = _api_data(response, "GetDocParserResult")
        batch = data.get("layouts") or []
        if not batch:
            break
        layouts.extend(batch)
        start += len(batch)
        if len(batch) < LAYOUT_STEP:
            break
    return layouts


def parse(pdf_path: Path, *, chain: ConverterChain = CHAIN_BASIC) -> DocmindResult:
    _require_credentials()
    client = _build_client()
    biz_id = _submit(client, pdf_path, chain)
    print(f"biz_id: {biz_id}", file=sys.stderr, flush=True)
    _poll(client, biz_id)
    layouts = _fetch_layouts(client, biz_id)
    return DocmindResult(biz_id=biz_id, layouts=layouts)
