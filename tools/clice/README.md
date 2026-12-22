# clice

上游：[clice-io/clice](https://github.com/clice-io/clice)（Apache-2.0），`clice-<version>.aarch64-unknown-linux-gnu.tar.gz`。

Upstream has no Android target. The package is the official aarch64 Linux build with one ELF header change, plus glibc.

## 与官方包的差异 / Differences from the official build (1.0.0)

| 部分 | 官方 | 本包 |
|---|---|---|
| `bin/clice` 的 `.interp` | `/lib/ld-linux-aarch64.so.1` | `../lib/ld-linux-aarch64.so.1` |
| `bin/clice` 的 RUNPATH | 没有 | `../lib` |
| `bin/clice` 的 `.dynstr` | 3800 字节 | 3807 字节（多了 RUNPATH 的字符串） |
| `bin/clice` 的 `.dynamic` | 480 字节 | 496 字节（多一项 `DT_RUNPATH`） |
| `bin/clice` 的 `.note.ABI-tag` | `0x2fc` | 内容不变，换了地址（程序头变长，占了原来的位置） |
| `bin/clice` 的其余段 | | 逐字节相同：没有改代码、没有重新编译 |
| 其余 318 个文件 | | 逐字节相同 |
| `lib/` 下的 6 个运行库 | 没有（用系统的 glibc） | Termux glibc 2.44：`ld-linux-aarch64.so.1`、`libc.so.6`、`libdl.so.2`、`libm.so.6`、`libpthread.so.0`、`librt.so.1` |
| `licenses/LGPL-2.1.txt`、`NOTICE-ANDROID.txt`、`aide-component.json` | 没有 | 新增 |

解释器与 RUNPATH 是相对路径，安装目录可以随意搬；代价是启动时**工作目录必须是 `bin`**（描述里的 `"launch": "cwd:bin"`）。

## 冒烟 / Smoke test

`clice --version`，再起一次 `clice serve`：`initialize` → 打开 `smoke/main.cpp` → 等到“未声明的标识符”诊断 → 在 `point.` 后补全出 `width`
→ `shutdown` / `exit` 退出码 0。

`clice --version` 不一定印发布的版本号：官方构建时看不到 git tag，就印占位的 `1.0.0+g<提交>`（1.2.0 印的是 `1.0.0+g125e55d`）。
所以认两种输出：`{version}`，或占位版本加官方 tag 所指的提交；别的提交构建的不认。
