# CodeGraph

上游：[colbymchenry/codegraph](https://github.com/colbymchenry/codegraph)（MIT），`codegraph-linux-arm64.tar.gz`，自带 Node.js。

The official build is not modified at all; the package only adds the runtime libraries.

## 与官方包的差异 / Differences from the official build (1.6.7)

| 部分 | 本包 |
|---|---|
| 官方的全部文件 | 逐字节相同 |
| `glibc/` | 新增：Termux glibc 2.44 的 6 个库，以及 gcc-libs-glibc 14.2.1-1 的 `libgcc_s.so.1`、`libstdc++.so.6`（去掉调试信息，装进内存的部分不变） |
| `licenses/`、`NOTICE-ANDROID.txt`、`aide-component.json` | 新增 |

官方二进制的解释器是 `/lib/ld-linux-aarch64.so.1`。启动时由 PRoot 把包里的 `glibc/` 绑定成 `/lib`
（描述里的 `"launch": "bind:glibc=/lib"`，即 `--bind=<安装根>/glibc:/lib`）并设 `LD_LIBRARY_PATH=/lib`。

## 冒烟 / Smoke test

用包里的加载器与库跑 `node lib/dist/bin/codegraph.js --version`，再对 `smoke/` 里的小工程跑一次 `init`。
