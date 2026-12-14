# AIDE-Plus-Tools

[English](README.md)

把开发工具官方的 **aarch64 Linux** 构建重新打成 **arm64 Android** 上能跑的包，作为 GitHub Release 发布，并列在
[`index.json`](index.json) 里。AIDE+ 读这个文件来安装、升级工具；这里不编译任何东西，应用也不内置任何工具。
kotlinc 例外：官方没有能在 Android 上跑的构建，包里是 AIDE+ 仓库构建好的文件。

| 工具 | 上游 | 改了什么 |
|---|---|---|
| clice（C/C++ 语言服务器） | [clice-io/clice](https://github.com/clice-io/clice) | `bin/clice` 的 ELF 解释器与 RUNPATH，见 [tools/clice](tools/clice/README.md) |
| CodeGraph（给 AI 用的代码图谱，自带 Node.js） | [colbymchenry/codegraph](https://github.com/colbymchenry/codegraph) | 不改，见 [tools/codegraph](tools/codegraph/README.md) |
| kotlinc（Kotlin 编译器，带 KSP 与常用编译器插件） | [JetBrains/kotlin](https://github.com/JetBrains/kotlin) | 在 AIDE+ 仓库里转成 DEX，由人发布，见 [tools/kotlinc](tools/kotlinc/README.md) |

这些是非官方的包。工具本身的问题请先确认官方构建上也有，再向上游反馈。

## 包里有什么

`<工具>-<上游官方版本>-android-arm64.zip`，只有一个根目录 `<工具>/`：

- 官方发布里的全部文件，除 `tool.json` 的 `patches` 列出的 ELF 以外逐字节相同；
- 程序需要的 GNU/Linux 运行库（glibc，有的还有 libstdc++ / libgcc），取自
  [Termux 的 glibc 软件包](https://github.com/termux-pacman/glibc-packages)，固定版本与 SHA-256；
- 许可证、`NOTICE-ANDROID.txt`（每一部分的来源、源码在哪取）与 `aide-component.json`（给程序读的描述）。

新 Release 的 tag、附件名与应用显示均使用上游官方版本。描述里的正数 `revision` 是为旧版 AIDE+ 保留的兼容字段：旧的 `-N` Release 继续留在索引里，官方版本使用比它们更大的兼容值。对相同官方 tag 重打时沿用该兼容值并替换同名附件，不创建新的修订号 Release。

设备要求：arm64、Android 8.0 及以上，并且有办法执行 glibc 的加载器（AIDE+ 用 PRoot；普通 Android 应用不能执行自己数据目录里的文件）。

## 怎么保证可信

- 输入是钉住的：上游包要同时符合 `tool.json` 里的 SHA-256（有的话）、GitHub 记录的附件摘要、上游自己的校验文件（有的话）；
  Termux 的包和里面每个库都要符合 `runtime/manifest.json`。
- 改完 ELF 后与官方的逐项比对：只有解释器、RUNPATH 和 patchelf 必须搬动的段可以不同，其余每个段、符号、动态段的项，
  以及装进内存的每个字节都要相同，否则打包失败（`packager/elf.py`）。
- 每个包打两次，字节必须相同；另一个任务再对照官方发布核对一遍，并在真的 arm64 机器上跑起来
  （clice 是 `--version` 加一次完整的 LSP 会话：诊断、补全、退出）。
- 发布先建草稿，附件传完才公开；已发布的不覆盖。
- 第三方 action 固定到提交；只有发布的两个任务有写权限；不需要任何密钥。

## index.json

`https://raw.githubusercontent.com/AndroidIDE-CN/AIDE-Plus-Tools/main/index.json`

放在 main 分支而不是 Release 附件：地址不变、能走 GitHub 镜像、有历史；换 Release 附件要先删后传，中间有一段时间取不到。
它每次都由**全部**已发布的 Release 重新算出来，重跑、并发、删 Release 都不会留下过时的条目；同时更新时后推的一方不是快进，
会取最新的再算一遍。

## 本地打包

Linux，Python 3.10 以上，patchelf 0.18.0（Ubuntu 24.04 自带的就是）：

```sh
python3 -m unittest                                   # 单元测试，不联网
python3 -m packager build --tool clice                # 最新稳定版；--version / --revision 指定
python3 -m packager verify out/clice-1.0.0-android-arm64.zip
python3 -m packager smoke  out/clice-1.0.0-android-arm64.zip   # 在 arm64 上，或装了 qemu-user binfmt 的机器
```

`qemu-user` 下 clice 的 LSP 冒烟会因为打不开数据库而失败（它不允许那么大的稀疏映射），要在 arm64 机器上跑。

## 发布

`release.yml` 每天看上游有没有新的稳定版。手动运行（*Actions → release → Run workflow*）可以指定版本、发预发布版，
或重打已发布的版本（`force`，复用同一官方 tag 与附件名）。手动选择 `kotlinc` 或 `all` 时也会从已发布的旧 kotlinc 包重封装。预发布版不会自动发布。

仓库设置里 *Actions → General → Workflow permissions* 保持只读即可，工作流自己申请需要的权限。
仓库 60 天没有活动时 GitHub 会停掉定时任务，重新启用这个工作流就行。

## 升级运行库

```sh
python3 -m packager runtime check          # 清单与 Termux 当前版本
python3 -m packager runtime update glibc   # 改写 runtime/manifest.json
```

加载器与 `libc.so.6` 必须同一次构建，所以整个包一起换。`sources` 里的源码地址要人工核对，开 PR（CI 会把全部工具打一遍、冒烟一遍），
合并后用 `force` 重新发布。Termux 只留最新的包，这里把用到的另存成 `runtime-<包>-<版本>` Release。

## 加一个工具

写 `tools/<id>/tool.json`（参照已有的）：上游仓库、tag 与附件的写法、主程序、要改的文件、运行库、许可证、冒烟步骤，
再把标识加进 `release.yml` 的选项。应用要先认识这个标识才会列出来。

## 许可证

脚本使用 [MIT 许可证](LICENSE)。包里的软件各有各的许可证，列在包内 `NOTICE-ANDROID.txt` 与 `licenses/`：clice 是 Apache-2.0，
CodeGraph 与 Node.js 是 MIT（Node.js 里还有别的组件，见其许可证文件），glibc 是 LGPL-2.1-or-later，
libstdc++ 与 libgcc 是 GPL-3.0-or-later 加 GCC 运行库例外。
