# Windows 桌面版：开发、构建与验证

[返回 README](../README.md)

## 从源码运行

安装含 Tcl/Tk 的 Python 3.10 或更新版本。在仓库根目录执行：

```bash
python -m glymorph.desktop
```

也可在 `pip install -e .` 后运行 `glymorph-desktop`。原有 `glymorph` 命令行和
`generate_variants()` API 保留。桌面运行层仅依赖 Python 标准库和随官方 Windows Python 提供的 Tk。

`desktop.py` 负责 Tk 控件与主线程事件循环；`desktop_model.py` 将表单转换为现有 CLI 校验器接受的参数，
再调用 `generate_variants()`。后台线程仅发送队列事件，不读取 Tk 变量或更新控件。
读取字体与生成均在后台执行，任务结束前禁止重复启动；关闭窗口时会要求等待任务完成。
输出沿用生成器的临时目录、读回校验、失败清理及拒绝覆盖机制。运行时可点击“取消生成”，在处理下一个字形或进入下一个阶段前取消并清理。

`live_preview.py` 使用同一个源字体快照、随机种子和变形函数，经过与导出一致的 float32 编码和读回。
`preview_panel.py` 在编辑停止 220 毫秒后提交预览，过期的计算会停止，结果只在主线程显示。
混排使用独立随机序列，同一个字在一轮内尽量不重复选取。为避免长文本和大字库阻塞，预览仅展示前 96 个字符。
磁盘估算取最多 24 个字形比较变形前后的压缩大小，再按套数估算整批结果和预览占用。它只用于提供量级参考。

正常启动时从 `%LOCALAPPDATA%\Glymorph\settings.json` 读取上次成功导出的参数，或在“恢复默认设置”后重置。
临时合成字体测试与普通用户配置隔离。自动产生的种子留在当前预览中，实际使用值记录在导出清单中。

## 构建 Windows x64 便携版

需要 **原生 Windows x64 CPython 3.14.4**，安装时包含 Tcl/Tk 与 pip。
这是构建机器的要求；发行包用户无需安装 Python。
构建脚本固定此版本和架构，并用锁文件固定 PyInstaller 及依赖的版本和 wheel SHA256。

在 Windows 终端进入仓库：

```powershell
py -3.14 packaging/build_windows.py
```

Python 3.14 的补丁版本须为 3.14.4；脚本会校验。需要网络下载锁定的构建依赖。
也可以指定绝对路径调用对应的 `python.exe`。
如果仓库在网络盘或 WSL 文件系统，建议把构建临时目录放到本机 Windows 磁盘：

```powershell
py -3.14 packaging/build_windows.py --work-dir "$env:TEMP\glymorph-windows-build"
```

脚本会：

1. 创建独立 venv，按 `packaging/requirements-windows.lock` 安装并校验构建依赖。
2. 在 Windows 执行单元测试和 Tk 窗口启动检查。
3. 仅复制 `glymorph/*.py`、桌面入口和 spec 到隔离的构建目录。个人字体、实验结果、Git 目录和凭据不参与分析。
4. 用 `packaging/Glymorph.spec` 构建无控制台窗口的 onedir 版本，包含 Python 和 Tcl/Tk 运行环境。
5. 写入便携使用说明、第三方许可、相对文件名的 SHA256 清单和不含本机路径的构建信息。
   检查冻结代码与文件，拒绝带有绝对源码路径或本机开发路径的包。
6. 打包为 ZIP，重新解压到含中文及空格的目录，核对每个文件的哈希。
7. 从解压目录启动实际 `Glymorph.exe`，在真实 Tk 事件循环内读取临时合成字体，取消一次生成并核查清理，随后用曲率延续与截断正态分布生成两套字体，逐点核对预览与导出结果。
   此时从 PATH 移除 Python，确认运行依靠包内环境；验证结果写入 JSON。

成功后输出：

```text
dist/
  Glymorph-0.5.0-windows-x64.zip
  Glymorph-0.5.0-windows-x64.sha256
  Glymorph-0.5.0-windows-x64-verification.json
```

只有解压后的程序验证通过，候选 ZIP 才会复制到 `dist/`。验证报告同时记录 ZIP 的 SHA256，
可据此检查报告与发行包是否对应。

ZIP 解压后的主程序位于 `Glymorph-0.5.0-windows-x64/Glymorph.exe`。
必须保留旁边的 `_internal` 文件夹。构建脚本可重复运行，会清理自身创建的暂存目录；
自定义工作目录必须为空或带有脚本此前创建的标记，以避免误删其他文件。

这里的可复现指固定构建输入、依赖和验证步骤；不承诺不同 Windows 系统上逐字节相同的 PE/ZIP 文件。
SHA256 用于核对实际交付的这一份包。第一版未做代码签名。

## 本地与发行包验证

```bash
python -m unittest discover -s tests -v
```

测试用临时合成字体覆盖：参数传递、中文及空格路径、两项独立开关、局部/整字参数依赖、
恢复默认、非法参数、损坏字体、输出冲突、模拟生成失败后的清理、主线程控件更新、
任务互斥、错误日志复制及预览浏览器入口。无图形显示的环境可跳过 Tk 窗口测试，Windows 构建另有强制 Tk 检查。

开发者也可以单独验证某个已解压的发行包：

```powershell
.\Glymorph.exe --smoke-test "$env:TEMP\glymorph-new-smoke-directory"
```

测试目录须尚不存在。该开关只用于构建验证，会显示真实窗口，生成测试数据，完成后退出；
根据目录内 `smoke-result.json` 的 `passed` 字段判断结果，不能只看窗口是否出现或进程退出码。
正常用户直接双击程序即可。

## 手动 Windows CI

`.github/workflows/windows-portable.yml` 仅配置 `workflow_dispatch`，不在 push 或创建 Release 时自动运行。
使用固定版本的 Python 和固定提交的 Actions，调用同一个构建脚本，成功后上传 ZIP、校验和及验证报告为临时 artifact。
工作流只申请仓库读取权限，不创建或修改 GitHub Release。
推送工作流、运行远端工作流和发布发行包均需先按项目发布规则获得确认。

## 平台边界与参考

Glymorph 0.5.0 于 2026-12-30 在 Windows 11 x64（10.0.26300）、CPython 3.14.4、Tcl/Tk 8.6.15 上验证。
Windows 和 WSL 下均通过 55 项测试。实际解压的 EXE 通过合成字体读取、取消清理、自定义命名、两套变体生成、
预览与读回结果逐点一致、中文及空格路径、原文件未修改检查。Windows 10、其他 DPI 配置及写字机实机仍待验证。

目标系统为 Windows 10/11 x64。Windows ARM64、32 位系统、客户端导入及物理写字机效果需另行验证。
单机 Windows 测试不能代表所有机器上的兼容性。
PyInstaller 必须在目标操作系统和架构上构建，不能把 Linux 下生成的程序当作 Windows EXE。
参见 [PyInstaller 构建原理](https://pyinstaller.org/en/stable/operating-mode.html) 和
[Python Tkinter 文档](https://docs.python.org/3/library/tkinter.html)。
