# 构建与验证

使用 Python 3.11 或更新版本，在仓库根目录创建并激活虚拟环境。命令行和 MCP 服务可直接从源码运行。

```shell
python mindskiff.py --help
python mindskiff_mcp.py --help
python -m pip install build pytest==8.4.2
python -m pytest -q test_console.py test_client_bundle.py test_agent_matrix.py
```

修改客户端读写器时，保留已支持的格式、会话 ID 与源文件原字节。用新旧记录分别验证读取、续聊后的再读取和回迁前缀。请只提交合成样本。更多场景见[持续验收](ACCEPTANCE.md)。

## 版本号准则

正式版采用[语义化版本](https://semver.org/lang/zh-CN/)的三段数字，按本次影响最大的变更决定升哪一位。升位后，右侧各位归零。只改文档、测试或构建流程时，通常随下次发版一起交付。

| 变更 | 升位 | 示例 |
| --- | --- | --- |
| 兼容的问题修复、排版调整、性能优化或打包修复 | 修订号 | `0.3.0 → 0.3.1`，修复窄屏截字 |
| 兼容的新功能、新客户端支持、新增可选参数或标记弃用 | 次版本号 | `0.3.1 → 0.4.0`，新增迁移方向 |
| 稳定接口发生不兼容变更 | 主版本号 | `1.4.2 → 2.0.0`，移除已弃用的接口 |

在 `0.x` 阶段，尚未稳定的公开接口可以在次版本中调整。发布说明须列出受影响的命令、配置和升级步骤。例如 `v0.4.0` 统一使用 MindSkiff 入口和配置名。公开接口和兼容承诺定稿后发布 `1.0.0`。

稳定接口包括 CLI 参数与输出、MCP 工具及其输入输出。任何版本都应保留原会话 ID、快照和迁移回执的读取或迁移路径。客户端版本、MCP 协议版本和回执格式版本独立管理。

### 版本来源和发布

1. 以最近一次正式发布为基线，在 `agent_runner.py` 的 `MINDSKIFF_VERSION` 设置版本。数字不补前导零。CLI、MCP、Python 包和 Windows 便携版都使用该值。Git 标签只加前缀 `v`，例如 `v0.3.1`。
2. 候选版采用 [Python 版本规范](https://packaging.python.org/en/latest/specifications/version-specifiers/)的写法，例如 `0.4.0rc1 → 0.4.0rc2 → 0.4.0`。候选版在 GitHub 标记为预发布，首页仍指向最近的正式版。发布正式版时同步更新 README 的下载入口和安装命令。
3. 从同一提交构建源码包、wheel 和便携版，验证离线安装和便携版入口。为三个文件生成 `SHA256SUMS`，将四个文件附到对应标签的 GitHub Release，写明变化和升级步骤。
4. 发布后核对下载链接与校验值。保留已发布的标签和安装包，修正已发布的文件时使用新版本号。

## Python 安装包

```shell
python -m build
python tools/check_wheel.py
```

构建先生成源码包，再用源码包生成 wheel。新增运行时文件时同步更新 `pyproject.toml` 的文件清单。分发包不应包含本机数据库、用户配置或历史备份。

检查脚本会比对源码版本、包名、包元数据和正式版的首页下载链接。GitHub Actions 构建版本标签时还会核对标签。随后脚本在仓库外建立临时用户目录、项目和虚拟环境，离线安装 wheel，检查命令行版本、能力矩阵、MCP 握手和中控台页面。

## 中控台字体

英文和数字使用 [Manrope](https://github.com/google/fonts/tree/731277002495d04cd9790f1ae3eddd88ec55a887/ofl/manrope)，中文使用 [Noto Sans SC](https://github.com/google/fonts/tree/731277002495d04cd9790f1ae3eddd88ec55a887/ofl/notosanssc)。分发时请保留 `assets/fonts` 中两份 SIL OFL 1.1 授权文件。中控台离线加载仓库中的 WOFF2 子集，项目名等动态内容缺少的字形由本机字体补齐。

新增中文界面文案后，可从上述链接下载两份可变字体和各自的 `OFL.txt`，按下表存入 `build/font-sources/`。运行 `python -m pip install "fonttools[woff]"` 和 `python tools/subset_fonts.py` 即可更新子集。正常安装和构建直接使用已有文件。

| 字体 | 字体文件 | 授权文件 |
| --- | --- | --- |
| Manrope | `Manrope.ttf` | `Manrope-OFL.txt` |
| Noto Sans SC | `NotoSansSC.ttf` | `NotoSansSC-OFL.txt` |

## Windows x64 便携包

在 Windows PowerShell 中完成上述构建后运行以下命令。打包工具会对照 [Python 官方发布页](https://www.python.org/downloads/release/python-31411/)核对嵌入式运行时的 SHA-256。升级运行时时需要同时更新版本、校验值和模块搜索路径文件名。

```powershell
New-Item -ItemType Directory -Force -Path build | Out-Null
Invoke-WebRequest https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip -OutFile build/python-3.14.11-embed-amd64.zip
$version = (python mindskiff.py --version).Split()[-1]
python tools/build_portable.py "dist/mindskiff_agent-$version-py3-none-any.whl"
```

解压 ZIP 到一个新目录，检查 `mindskiff.cmd --version`、`mindskiff-mcp.cmd --version` 和 `Open Console.cmd`。请保留包内的 `LICENSE`、`NOTICE` 和 `runtime/LICENSE.txt`。
