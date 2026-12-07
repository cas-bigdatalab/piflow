from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers.corpus_router import router
from security.auth_dependency import get_current_user_with_token


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _build_dataseek_client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user_with_token] = lambda: {
        "user_id": "user-1",
        "user_name": "tester",
        "is_admin": False,
        "access_token": "user-token",
    }
    return TestClient(app)


def test_list_corpus_connectors_endpoint(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.list_connector_details",
        lambda page_num, page_size, keyword=None: {
            "items": [
                {
                    "connector": {"connectorId": "DS-NODE-1", "name": "连接器节点1"},
                }
            ],
            "pagination": {"pageNum": page_num, "pageSize": page_size, "total": 1},
        },
    )

    with _build_client() as client:
        response = client.post("/corpus/connector/list", json={"pageNum": 1, "pageSize": 10})

    assert response.status_code == 200
    assert response.json()["code"] == 200
    assert response.json()["result"]["items"][0]["connector"]["connectorId"] == "DS-NODE-1"


def test_list_corpus_datasets_endpoint(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.list_dataset_details",
        lambda page_num, page_size, filters=None: {
            "items": [
                {
                    "id": "dataset-1",
                    "cstr": "ES-CORPUS-B138",
                    "title": "dataset title",
                    "connectorId": "DS-NODE-1",
                    "fromName": "连接器节点1",
                    "connectors": [
                        {
                            "connectorId": "DS-NODE-1",
                            "fromName": "连接器节点1",
                            "connectorOrganization": "中国地震台网中心",
                            "name": "中国地震台网中心",
                            "status": "可用",
                            "sync": "2026-08-07 11:52",
                            "recommended": True,
                        }
                    ],
                    "replicaCount": 1,
                    "name": "中国地震台网中心",
                }
            ],
            "pagination": {"pageNum": page_num, "pageSize": page_size, "total": 1},
        },
    )

    with _build_client() as client:
        response = client.post(
            "/corpus/dataset/list",
            json={"pageNum": 1, "pageSize": 10, "title": "地震", "from": "connector-1"},
        )

    assert response.status_code == 200
    assert response.json()["code"] == 200
    assert response.json()["result"]["items"][0]["id"] == "dataset-1"
    assert response.json()["result"]["items"][0]["connectors"][0]["connectorId"] == "DS-NODE-1"
    assert response.json()["result"]["items"][0]["replicaCount"] == 1


def test_get_available_corpus_dataset_total_endpoint(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.get_available_dataset_total",
        lambda: 42,
    )

    with _build_client() as client:
        response = client.get("/corpus/dataset/available-total")

    assert response.status_code == 200
    assert response.json() == {"code": 200, "result": {"total": 42}}


def test_submit_corpus_dataset_to_dataseek_endpoint(monkeypatch):
    monkeypatch.setattr(
        "services.dataseek_service.get_dataset_detail_by_cstr",
        lambda cstr: {
            "title": "共和县光伏观测站",
            "description": "",
            "keywords": None,
            "field": "地球科学",
        },
    )
    monkeypatch.setattr(
        "services.dataseek_service.get_dataset_files_by_cstr",
        lambda cstr: {"code": 200, "data": [{"path": "/mnt/corpus/corpus/ST001-CAMPBELL-B001"}]},
    )

    with _build_dataseek_client() as client:
        response = client.post(
            "/corpus/dataset/dataseek-submit",
            json={"cstr": "ST001-CAMPBELL-B001"},
        )

    assert response.status_code == 200
    assert response.json()["message"] == "success"
    assert response.json()["result"] == {
        "external_id": "ST001-CAMPBELL-B001",
        "name": "共和县光伏观测站",
        "summary": "共和县光伏观测站",
        "keywords": ["地球科学"],
        "storage_directory": "/mnt/corpus/corpus/ST001-CAMPBELL-B001",
        "token": "user-token",
    }


def test_submit_corpus_dataset_does_not_submit_without_path(monkeypatch):
    monkeypatch.setattr(
        "services.dataseek_service.get_dataset_detail_by_cstr",
        lambda cstr: {
            "title": "dataset",
            "raw": {"description": "description", "keywords": ["地球科学"]},
        },
    )
    monkeypatch.setattr("services.dataseek_service.get_dataset_files_by_cstr", lambda cstr: {"data": []})

    with _build_dataseek_client() as client:
        response = client.post(
            "/corpus/dataset/dataseek-submit",
            json={"cstr": "ST001-CAMPBELL-B001"},
        )

    assert response.status_code == 400
    assert response.json()["code"] == 400
    assert "未返回有效目录" in response.json()["message"]


def test_submit_corpus_dataset_uses_first_file_record_path(monkeypatch):
    monkeypatch.setattr(
        "services.dataseek_service.get_dataset_detail_by_cstr",
        lambda cstr: {"title": "dataset", "description": "description", "keywords": ["地球科学"]},
    )
    monkeypatch.setattr(
        "services.dataseek_service.get_dataset_files_by_cstr",
        lambda cstr: {"code": 200, "data": [
            {"path": "/mnt/corpus/first"},
            {"path": "/mnt/corpus/second"},
        ]},
    )

    with _build_dataseek_client() as client:
        response = client.post("/corpus/dataset/dataseek-submit", json={"cstr": "dataset-001"})

    assert response.status_code == 200
    assert response.json()["result"]["storage_directory"] == "/mnt/corpus/first"


def test_submit_corpus_dataset_rejects_file_path(monkeypatch, tmp_path):
    file_path = tmp_path / "sample.txt"
    file_path.write_text("sample", encoding="utf-8")
    monkeypatch.setattr(
        "services.dataseek_service.get_dataset_detail_by_cstr",
        lambda cstr: {"title": "dataset", "description": "description", "keywords": ["地球科学"]},
    )
    monkeypatch.setattr(
        "services.dataseek_service.get_dataset_files_by_cstr",
        lambda cstr: {"code": 200, "data": [{"path": str(file_path)}]},
    )

    with _build_dataseek_client() as client:
        response = client.post("/corpus/dataset/dataseek-submit", json={"cstr": "dataset-001"})

    assert response.status_code == 400
    assert response.json()["code"] == 400
    assert "路径指向文件而非目录" in response.json()["message"]


def test_list_corpus_connectors_endpoint_passes_keyword(monkeypatch):
    seen = {}

    def fake_list_connector_details_with_resources(page_num, page_size, keyword=None):
        seen["page_num"] = page_num
        seen["page_size"] = page_size
        seen["keyword"] = keyword
        return {"items": [], "pagination": {"pageNum": page_num, "pageSize": page_size, "total": 0}}

    monkeypatch.setattr(
        "routers.corpus_router.list_connector_details",
        fake_list_connector_details_with_resources,
    )

    with _build_client() as client:
        response = client.post(
            "/corpus/connector/list",
            json={"pageNum": 2, "pageSize": 20, "keyword": "地球"},
        )

    assert response.status_code == 200
    assert seen == {"page_num": 2, "page_size": 20, "keyword": "地球"}


def test_list_corpus_datasets_endpoint_passes_filters(monkeypatch):
    seen = {}

    def fake_list_dataset_details(page_num, page_size, filters=None):
        seen["page_num"] = page_num
        seen["page_size"] = page_size
        seen["filters"] = filters
        return {"items": [], "pagination": {"pageNum": page_num, "pageSize": page_size, "total": 0}}

    monkeypatch.setattr("routers.corpus_router.list_dataset_details", fake_list_dataset_details)

    with _build_client() as client:
        response = client.post(
            "/corpus/dataset/list",
            json={
                "pageNum": 2,
                "pageSize": 20,
                "id": "dataset-1",
                "title": "地震",
                "from": "connector-1",
                "source": "新闻资讯",
                "dataSource": "浦江实验室",
            },
        )

    assert response.status_code == 200
    assert seen["page_num"] == 2
    assert seen["page_size"] == 20
    assert seen["filters"]["id"] == "dataset-1"
    assert seen["filters"]["title"] == "地震"
    assert seen["filters"]["from"] == "connector-1"
    assert seen["filters"]["source"] == "新闻资讯"
    assert seen["filters"]["dataSource"] == "浦江实验室"


def test_list_corpus_datasets_v2_endpoint_passes_filters(monkeypatch):
    seen = {}

    def fake_list_dataset_details_v2(page_num, page_size, filters=None):
        seen["page_num"] = page_num
        seen["page_size"] = page_size
        seen["filters"] = filters
        return {"items": [{"id": "dataset-1", "replicaCount": 1}], "pagination": {"pageNum": page_num, "pageSize": page_size, "total": 1}}

    monkeypatch.setattr("routers.corpus_router.list_dataset_details_v2", fake_list_dataset_details_v2)

    with _build_client() as client:
        response = client.post(
            "/corpus/dataset/list/v2",
            json={
                "pageNum": 2,
                "pageSize": 20,
                "id": "dataset-1",
                "title": "地震",
                "from": "connector-1",
            },
        )

    assert response.status_code == 200
    assert response.json()["result"]["items"][0]["replicaCount"] == 1
    assert seen["page_num"] == 2
    assert seen["page_size"] == 20
    assert seen["filters"]["id"] == "dataset-1"
    assert seen["filters"]["title"] == "地震"
    assert seen["filters"]["from"] == "connector-1"


def test_get_corpus_dataset_detail_endpoint(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.get_dataset_detail",
        lambda dataset_id: {
            "id": dataset_id,
            "cstr": "ES-CORPUS-B138",
            "title": "dataset title",
            "connectorId": "DS-NODE-1",
            "fromName": "连接器节点1",
            "connectors": [
                {
                    "connectorId": "DS-NODE-1",
                    "fromName": "连接器节点1",
                    "connectorOrganization": "中国地震台网中心",
                    "name": "中国地震台网中心",
                    "status": "可用",
                    "sync": "2026-08-07 11:52",
                    "recommended": True,
                }
            ],
            "replicaCount": 1,
            "name": "中国地震台网中心",
        },
    )

    with _build_client() as client:
        response = client.post(
            "/corpus/dataset/detail",
            json={"datasetId": "6a744595d38ea034d388c7b4"},
        )

    assert response.status_code == 200
    assert response.json()["code"] == 200
    assert response.json()["result"]["dataset"]["id"] == "6a744595d38ea034d388c7b4"
    assert response.json()["result"]["dataset"]["connectors"][0]["connectorId"] == "DS-NODE-1"


def test_get_corpus_dataset_by_cstr_endpoint(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.get_dataset_detail_by_cstr",
        lambda cstr: {
            "id": "6aa7b5fcd73768d1650bd7d1",
            "cstr": cstr,
            "title": "共和县光伏观测站campbell仪器观测数据集",
            "source": "西宁共和县光伏观测站",
        },
    )

    with _build_client() as client:
        response = client.get(
            "/corpus/dataset/by-cstr",
            params={"cstr": "ST001-CAMPBELL-B001"},
        )

    assert response.status_code == 200
    assert response.json()["code"] == 200
    assert response.json()["result"]["dataset"]["cstr"] == "ST001-CAMPBELL-B001"
    assert response.json()["result"]["dataset"]["title"] == "共和县光伏观测站campbell仪器观测数据集"


def test_get_corpus_dataset_preview_uses_directory_directly_when_file_id_is_present(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.should_query_dataset_directory",
        lambda cstr: (_ for _ in ()).throw(AssertionError("should not inspect source when fileId is present")),
    )
    monkeypatch.setattr(
        "routers.corpus_router.get_dataset_directory",
        lambda cstr, file_id=None: {"code": 200, "data": [{"fileId": file_id}]},
    )

    with _build_client() as client:
        response = client.get(
            "/corpus/dataset/preview",
            params={"cstr": "1928844366999224320", "fileId": "4003697"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "code": 200,
        "result": {"mode": "directory", "data": {"code": 200, "data": [{"fileId": "4003697"}]}},
    }


def test_get_corpus_dataset_preview_selects_preview_when_source_is_not_directory(monkeypatch):
    monkeypatch.setattr("routers.corpus_router.should_query_dataset_directory", lambda cstr: False)
    monkeypatch.setattr(
        "routers.corpus_router.get_dataset_preview",
        lambda cstr: {"code": 200, "data": {"cstr": cstr}},
    )

    with _build_client() as client:
        response = client.get("/corpus/dataset/preview", params={"cstr": "dataset_001"})

    assert response.status_code == 200
    assert response.json()["result"] == {
        "mode": "preview",
        "data": {"code": 200, "data": {"cstr": "dataset_001"}},
    }


def test_get_corpus_dataset_preview_selects_directory_root_when_source_requires_it(monkeypatch):
    monkeypatch.setattr("routers.corpus_router.should_query_dataset_directory", lambda cstr: True)
    monkeypatch.setattr(
        "routers.corpus_router.get_dataset_directory",
        lambda cstr, file_id=None: {"code": 200, "data": [{"fileId": "4003697"}]},
    )

    with _build_client() as client:
        response = client.get("/corpus/dataset/preview", params={"cstr": "1928844366999224320"})

    assert response.status_code == 200
    assert response.json()["result"] == {
        "mode": "directory",
        "data": {"code": 200, "data": [{"fileId": "4003697"}]},
    }


def test_create_rustfs_service_account_endpoint(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.create_rustfs_temporary_credentials",
        lambda ttl, name=None, description=None: {
            "credentials": {
                "accessKey": "temp-ak",
                "secretKey": "temp-sk",
                "expiration": "2026-08-26T09:09:00Z",
            }
        },
    )

    with _build_client() as client:
        response = client.post(
            "/corpus/rustfs/service-account",
            json={"ttl": "30s", "name": "mount-test", "description": "temporary"},
        )

    assert response.status_code == 200
    assert response.json()["code"] == 200
    assert response.json()["result"]["credentials"]["accessKey"] == "temp-ak"


def test_create_rustfs_service_account_endpoint_rejects_invalid_ttl(monkeypatch):
    def fake_create(ttl, name=None, description=None):
        raise ValueError("ttl must look like '30s', '5m', '1h', or '1d'")

    monkeypatch.setattr(
        "routers.corpus_router.create_rustfs_temporary_credentials",
        fake_create,
    )

    with _build_client() as client:
        response = client.post(
            "/corpus/rustfs/service-account",
            json={"ttl": "abc"},
        )

    assert response.status_code == 400
    assert response.json()["detail"] == "ttl must look like '30s', '5m', '1h', or '1d'"


def test_get_rustfs_mount_info_endpoint(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.build_rustfs_mount_info",
        lambda file_name: {
            "fileName": "chem-corpus-k037.tar",
            "mountDirName": "CHEM-CORPUS-K037",
            "mountPath": "/mnt/corpus/CHEM-CORPUS-K037",
            "ttl": "5m",
            "credentials": {
                "accessKey": "temp-ak",
                "secretKey": "temp-sk",
                "expiration": "2026-08-26T09:09:00Z",
            },
            "script": "rclone script",
        },
    )

    with _build_client() as client:
        response = client.post(
            "/corpus/rustfs/mount-info",
            json={"fileName": "chem-corpus-k037"},
        )

    assert response.status_code == 200
    assert response.json()["code"] == 200
    assert response.json()["result"]["fileName"] == "chem-corpus-k037.tar"
    assert response.json()["result"]["mountDirName"] == "CHEM-CORPUS-K037"


def test_get_rustfs_mount_info_endpoint_rejects_invalid_input(monkeypatch):
    def fake_build(file_name):
        raise ValueError("fileName is required")

    monkeypatch.setattr(
        "routers.corpus_router.build_rustfs_mount_info",
        fake_build,
    )

    with _build_client() as client:
        response = client.post(
            "/corpus/rustfs/mount-info",
            json={"fileName": "   "},
        )

    assert response.status_code == 400
    assert response.json()["detail"] == "fileName is required"


def test_get_corpus_dataset_file_jsonl_endpoint(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.get_dataset_file_jsonl",
        lambda cstr: {
            "cstr": cstr,
            "fileName": "sample.jsonl",
            "downloadUrl": "http://example.com/sample.jsonl",
            "json": [{"id": 1}, {"id": 2}],
        },
    )

    with _build_client() as client:
        response = client.get("/dataset/downloadDatasetFileAsJsonl/ES-CORPUS-B138")

    assert response.status_code == 200
    assert response.json()["code"] == 200
    assert response.json()["result"]["json"][0]["id"] == 1


def test_get_corpus_connector_latency_endpoint(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.get_corpus_connector_latency",
        lambda connector_id: {
            "connectorId": connector_id,
            "remote_grpc_target": "10.0.82.213:50061",
            "latency_ms": 12.345,
        },
    )

    with _build_client() as client:
        response = client.get("/corpus/connector/latency?id=DS-NODE-1")

    assert response.status_code == 200
    assert response.json()["code"] == 200
    assert response.json()["result"]["connectorId"] == "DS-NODE-1"
    assert response.json()["result"]["latency_ms"] == 12.345


def test_list_corpus_connectors_endpoint_rejects_invalid_page(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.list_connector_details_with_resources",
        lambda page_num, page_size, keyword=None: (_ for _ in ()).throw(ValueError("page_num must be positive")),
    )

    with _build_client() as client:
        response = client.post("/corpus/connector/list", json={"pageNum": 0, "pageSize": 10})

    assert response.status_code == 400
    assert response.json()["detail"] == "page_num must be positive"


def test_corpus_connector_proxy_endpoints(monkeypatch):
    monkeypatch.setattr(
        "routers.corpus_router.create_corpus_connector",
        lambda payload: {"op": "save", "payload": payload},
    )
    monkeypatch.setattr(
        "routers.corpus_router.update_corpus_connector",
        lambda payload: {"op": "update", "payload": payload},
    )
    monkeypatch.setattr(
        "routers.corpus_router.delete_corpus_connector",
        lambda connector_id: {"op": "delete", "id": connector_id},
    )
    monkeypatch.setattr(
        "routers.corpus_router.disable_corpus_connector",
        lambda connector_id: {"op": "disable", "id": connector_id},
    )
    monkeypatch.setattr(
        "routers.corpus_router.get_corpus_connector_detail",
        lambda connector_id: {"op": "detail", "id": connector_id},
    )
    monkeypatch.setattr(
        "routers.corpus_router.enable_corpus_connector",
        lambda connector_id: {"op": "enable", "id": connector_id},
    )
    monkeypatch.setattr(
        "routers.corpus_router.get_corpus_connector_tree",
        lambda: {"op": "tree"},
    )

    with _build_client() as client:
        save_res = client.post("/corpus/connector/save", json={"name": "demo"})
        update_res = client.post("/corpus/connector/update", json={"id": "c-1"})
        detail_res = client.get("/corpus/connector/detail", params={"id": "c-1"})
        delete_res = client.get("/corpus/connector/delete", params={"id": "c-1"})
        disable_res = client.get("/corpus/connector/disable", params={"id": "c-1"})
        enable_res = client.get("/corpus/connector/enable", params={"id": "c-1"})
        tree_res = client.get("/corpus/connector/tree")

    assert save_res.status_code == 200
    assert save_res.json()["result"]["op"] == "save"
    assert update_res.json()["result"]["op"] == "update"
    assert detail_res.json()["result"]["op"] == "detail"
    assert delete_res.json()["result"]["op"] == "delete"
    assert disable_res.json()["result"]["op"] == "disable"
    assert enable_res.json()["result"]["op"] == "enable"
    assert tree_res.json()["result"]["op"] == "tree"
