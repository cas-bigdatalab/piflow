# Workspace Files：用户工作区接口

## 1. 基础信息

Swagger 分组：`Workspace Files`

基础路径：

```text
/api/piflow/v1
```

完整接口地址由“基础路径 + 路由路径”组成。例如：

```text
POST /api/piflow/v1/workspace/list
```

除文件上传接口使用 `multipart/form-data` 外，其余接口使用 JSON 请求体。所有用户工作区接口都通过 `user_id` 隔离数据，路径只能访问该用户自己的工作区。

## 2. 路径约定

| 路径 | 含义 |
|---|---|
| `""` 或 `/` | 用户工作区根目录 |
| `/temp` | 用户工作区中的临时目录 |
| `/outputs` | 用户工作区中的输出目录 |
| `/artifacts` | 用户工作区中的产物目录 |

接口返回的文件路径通常是以 `/` 开头的用户虚拟路径，例如：

```text
/temp/example.csv
```

不要传入包含 `..` 的路径。越界路径会返回 `400`。

## 3. 上传文件到会话临时目录

```http
POST /workspace/upload
Content-Type: multipart/form-data
```

表单字段：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---:|---|
| `user_id` | string | 是 | 用户 ID |
| `thread_id` | string | 是 | 会话 ID |
| `message_id` | string | 是 | 消息 ID |
| `file` | file | 是 | 上传文件 |

文件会保存到用户工作区：

```text
/temp/{thread_id}/{message_id}_{filename}
```

请求示例：

```bash
curl -X POST "/api/piflow/v1/workspace/upload" \
  -F "user_id=user-001" \
  -F "thread_id=thread-001" \
  -F "message_id=message-001" \
  -F "file=@/tmp/example.csv"
```

成功返回：

```json
{
  "file_id": "file-001",
  "user_id": "user-001",
  "thread_id": "thread-001",
  "message_id": "message-001",
  "path": "/temp/thread-001/message-001_example.csv",
  "original_filename": "example.csv",
  "type_code": "local",
  "source_id": "",
  "size": 1024,
  "content_type": "text/csv"
}
```

## 4. 查询用户目录

```http
POST /workspace/list
```

请求：

```json
{
  "user_id": "user-001",
  "dir_path": "/temp",
  "page": 1,
  "page_size": 20
}
```

字段说明：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---:|---|
| `user_id` | string | 是 | 用户 ID |
| `dir_path` | string | 否 | 要查询的目录，默认根目录 |
| `page` | integer | 否 | 页码，从 `1` 开始 |
| `page_size` | integer | 否 | 每页数量 |

`page` 和 `page_size` 必须同时提供；不提供时返回全部目录项。

成功返回：

```json
{
  "user_id": "user-001",
  "dir_path": "/temp",
  "items": [
    {
      "name": "example.csv",
      "path": "/temp/example.csv",
      "type": "file",
      "size": 1024,
      "last_modified": "2026-11-11T10:00:00"
    }
  ],
  "pagination": {
    "page": 1,
    "page_size": 20,
    "total": 1,
    "total_pages": 1,
    "has_more": false
  }
}
```

未分页时响应中不包含 `pagination`。

## 5. 创建用户目录

```http
POST /workspace/mkdir
```

请求：

```json
{
  "user_id": "user-001",
  "dir_path": "/temp/project-a"
}
```

成功返回：

```json
{
  "user_id": "user-001",
  "dir_path": "/temp/project-a"
}
```

目录已存在时接口不会报错，会返回现有目录路径。

## 6. 重命名文件或文件夹

```http
POST /workspace/rename
```

文件和文件夹都支持重命名。文件夹重命名后，其下的所有内容会一并保留。

请求：

```json
{
  "user_id": "user-001",
  "path": "/temp/project-a",
  "new_name": "project-b"
}
```

字段说明：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---:|---|
| `user_id` | string | 是 | 用户 ID |
| `path` | string | 是 | 待重命名的文件或文件夹路径 |
| `new_name` | string | 是 | 新名称，只能是单个文件或文件夹名称，不能包含 `/`、`\\` 或 `..` |

成功返回：

```json
{
  "user_id": "user-001",
  "source_path": "/temp/project-a",
  "target_path": "/temp/project-b",
  "type": "directory"
}
```

`type` 可能为 `file` 或 `directory`。目标名称已存在时返回 `409`。

## 7. 移动文件或文件夹

```http
POST /workspace/move
```

文件和文件夹都支持移动。`destination_dir` 必须是用户工作区内已存在的目录。

请求：

```json
{
  "user_id": "user-001",
  "path": "/temp/project-b",
  "destination_dir": "/outputs"
}
```

成功返回：

```json
{
  "user_id": "user-001",
  "source_path": "/temp/project-b",
  "target_path": "/outputs/project-b",
  "type": "directory"
}
```

移动时保留原名称；如果目标目录中已存在同名文件或文件夹，返回 `409`。不允许将文件夹移动到自身或其子目录中。

## 8. 上传文件到用户指定目录

```http
POST /workspace/upload/path
Content-Type: multipart/form-data
```

表单字段：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---:|---|
| `user_id` | string | 是 | 用户 ID |
| `dir_path` | string | 否 | 目标目录，默认用户根目录 |
| `file` | file | 是 | 上传文件 |

请求示例：

```bash
curl -X POST "/api/piflow/v1/workspace/upload/path" \
  -F "user_id=user-001" \
  -F "dir_path=/temp/project-a" \
  -F "file=@/tmp/example.csv"
```

成功返回：

```json
{
  "user_id": "user-001",
  "dir_path": "/temp/project-a",
  "path": "/temp/project-a/example.csv",
  "original_filename": "example.csv",
  "size": 1024,
  "content_type": "text/csv"
}
```

如果目标目录不存在，服务端会自动创建。

## 9. 删除单个文件

```http
POST /workspace/file/delete
```

请求：

```json
{
  "user_id": "user-001",
  "path": "/temp/example.csv"
}
```

成功返回：

```json
{
  "user_id": "user-001",
  "deleted": {
    "path": "/temp/example.csv",
    "type": "file"
  }
}
```

该接口只能删除文件，传入目录会返回 `400`。

## 10. 删除单个目录

```http
POST /workspace/directory/delete
```

请求格式与删除文件相同：

```json
{
  "user_id": "user-001",
  "path": "/temp/project-a"
}
```

成功返回：

```json
{
  "user_id": "user-001",
  "deleted": {
    "path": "/temp/project-a",
    "type": "directory"
  }
}
```

目录会递归删除。该接口只能删除目录，传入文件会返回 `400`。

## 11. 批量删除文件或目录

```http
POST /workspace/delete/batch
```

请求：

```json
{
  "user_id": "user-001",
  "paths": [
    "/temp/example.csv",
    "/temp/project-a"
  ]
}
```

成功返回：

```json
{
  "user_id": "user-001",
  "deleted": [
    {
      "path": "/temp/example.csv",
      "type": "file"
    }
  ],
  "failed": [
    {
      "path": "/temp/project-a",
      "status_code": 404,
      "detail": "path not found"
    }
  ]
}
```

批量删除采用部分成功模式：单个路径失败不会阻止其他路径继续删除，失败项会放入 `failed`。

## 12. 批量下载用户文件

```http
POST /workspace/download/batch
```

请求：

```json
{
  "user_id": "user-001",
  "paths": [
    "/temp/example.csv",
    "/outputs/result.json"
  ]
}
```

返回规则：

- 只有一个文件：直接返回该文件，`Content-Type: application/octet-stream`。
- 多个文件：返回 ZIP 文件，`Content-Type: application/zip`。
- 只有一个目录：返回以目录名命名的 ZIP 文件。

该接口不允许直接下载用户工作区根目录。

## 13. 复制默认临时文件

```http
POST /workspace/temp/copy-default-files
```

请求：

```json
{
  "user_id": "user-001"
}
```

服务端会尝试将默认文件复制到用户的 `/temp` 目录，并返回每个文件的状态。

成功返回：

```json
{
  "user_id": "user-001",
  "target_dir": "/temp",
  "items": [
    {
      "source_path": "/temp/Akcay.pdf",
      "target_path": "/temp/Akcay.pdf",
      "filename": "Akcay.pdf",
      "status": "copied"
    },
    {
      "source_path": "/temp/missing.csv",
      "target_path": "/temp/missing.csv",
      "filename": "missing.csv",
      "status": "missing"
    }
  ]
}
```

文件状态可能为：

| 状态 | 含义 |
|---|---|
| `copied` | 已复制 |
| `missing` | 源文件不存在 |
| `not_file` | 源路径不是文件 |

## 14. 下载用户工作区文件

```http
GET /workspace/download?user_id=user-001&path=/temp/example.csv
```

查询参数：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---:|---|
| `user_id` | string | 是 | 用户 ID |
| `path` | string | 是 | 用户虚拟文件路径 |

成功时直接返回文件流，响应类型为：

```text
application/octet-stream
```

该接口只能下载文件，不能下载目录。

## 15. 不属于用户工作区接口的路由

下面的接口虽然也属于 `Workspace Files` 分组，但不绑定 `user_id`，不纳入本用户工作区接口文档：

```http
GET /workspace/download/root?path=/some/root/file
```

该接口访问的是工作区公共根路径，而不是某个用户隔离目录。

## 16. 通用错误

| HTTP 状态码 | 常见场景 |
|---:|---|
| `400` | `user_id` 为空、参数缺失、路径非法、路径类型不匹配、分页参数非法、路径越界 |
| `404` | 目录、文件或目标路径不存在 |
| `200` | 操作成功 |

错误响应示例：

```json
{
  "detail": "path escapes user workspace"
}
```

## 17. 推荐调用流程

上传并读取文件：

```text
upload 或 upload/path
  → list
  → download 或 download/batch
```

创建目录并上传：

```text
mkdir
  → upload/path
  → list
```

删除文件：

```text
list
  → file/delete 或 delete/batch
```
