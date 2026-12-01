"""把官方 aarch64 Linux 构建重新打成 Android 上能跑的 glibc 包。

只用 Python 标准库；外部命令只有 patchelf（打包）与 qemu-aarch64（在 x86 上冒烟时才用）。
"""
