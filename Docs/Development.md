# 开发与测试

[返回主页](../README.md) · [性能与盲测报告](M6_Eval/performance_and_blind_eval_report.md)

Swift 原生界面位于 [Sources](../Sources)，Python 后端位于 [Backend](../Backend)。网页剪藏扩展见 [ChromeExtension](../ChromeExtension)，Swift 测试见 [Tests](../Tests)。

## 后端测试

在仓库根目录使用 Python 3.12 运行，无需打包应用。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=Backend python3 -B -m unittest discover -s Backend -p "test_*.py" -v
```

## 构建 macOS 应用

需要 Apple Silicon Mac、macOS 26+ 和 Xcode 命令行工具。当前[构建脚本](../Scripts/build.sh)还需要一个可信的应用 ZIP，内含 `个人数字记忆.app/Contents/Resources/` 下的 `runtime/` 和 `bin/`。GitHub 自动生成的源码 ZIP 不包含这些运行时文件。

将下方路径换成本机已有的应用 ZIP。构建完成后，[测试脚本](../Scripts/test.sh)会从输出目录读取应用包。

```bash
export PDM_RUNTIME_SEED_ZIP="/path/to/个人数字记忆.app.zip"
bash Scripts/build.sh
bash Scripts/test.sh
```

默认输出目录为 `dist/`，可通过 `PDM_DIST_DIR` 修改。历史测试数据和当时的实验条件见[早期版本记录](https://github.com/JAYDJY/personal-digital-memory/blob/b65cd0a034bf8c06f171a9da034fab4ea73255dc/README.md)。
