# 构建与验证

使用 Python 3.11 或更新版本，在仓库根目录创建并激活虚拟环境。命令行和 MCP 服务可直接从源码运行。

```shell
python mindcore.py --help
python mindcore_mcp.py --help
python -m pip install build pytest==8.4.2
python -m pytest -q test_console.py test_client_bundle.py test_agent_matrix.py
```

修改客户端读写器时，保留已支持的格式、会话 ID 与源文件原字节。用新旧记录分别验证读取、续聊后的再读取和回迁前缀。请只提交合成样本。更多场景见[持续验收](ACCEPTANCE.md)。

## Python 安装包

```shell
python -m build
python tools/check_wheel.py
```

版本取自 `agent_runner.py` 的 `MINDCORE_VERSION`。构建先生成源码包，再用源码包生成 wheel。新增运行时文件时同步更新 `pyproject.toml` 的文件清单。分发包不应包含本机数据库、用户配置或历史备份。

检查脚本会在仓库外建立临时用户目录、项目和虚拟环境，离线安装 wheel，检查版本、能力矩阵、MCP 握手和中控台页面。若 `dist` 内有多个版本，请把目标 wheel 的路径传给脚本。

## Windows x64 便携包

在 Windows PowerShell 中完成上述构建后运行以下命令。打包工具会对照 [Python 官方发布页](https://www.python.org/downloads/release/python-31411/)核对嵌入式运行时的 SHA-256。升级运行时时需要同时更新版本、校验值和模块搜索路径文件名。

```powershell
New-Item -ItemType Directory -Force -Path build | Out-Null
Invoke-WebRequest https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip -OutFile build/python-3.14.11-embed-amd64.zip
python tools/build_portable.py dist/mindcore_agent-0.3.0-py3-none-any.whl
```

解压 ZIP 到一个新目录，检查 `mindcore.cmd --version`、`mindcore-mcp.cmd --version` 和 `Open Console.cmd`。请保留包内的 `LICENSE`、`NOTICE` 和 `runtime/LICENSE.txt`。
