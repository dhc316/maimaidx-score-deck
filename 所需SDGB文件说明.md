# maimai-cn-dhcToolkit 运行所需的 SDGB 文件清单

本工具不包含任何 SDGB 游戏程序或资源文件，支持以下**双模式**读取依赖资源（**无需启动游戏本体**）：

1. **内置目录模式（推荐便携）**：直接将下述文件按原有相对目录结构放入软件根目录的 `sdgb-deps/` 文件夹中，启动软件会自动识别（也可在「设备与设置 → 使用内置 sdgb-deps」一键切换）。
2. **外部目录模式**：在软件「设备与设置 → 选择外部 Package 目录」中指向电脑上已有的客户端 `Package` 目录。

当前已适配舞萌DX2027（曲库与定数已同步；核心通信组件沿用兼容的 `ROM 1.55.01` 规则，并自动兼容 `StreamingAssets` 下 `A000`、`A021`、`N011`、`N021`、`N031` 等新曲目包）。

## 1. 必选核心文件（相对 Package 目录）

缺少以下任意文件将无法通过自检、联网检查或扫码登录：

| 相对路径 | 用途（只读，不启动游戏） | SHA-256 校验（1.55.01） |
| --- | --- | --- |
| `config_common.json` | 读取初始化通信配置（`allnet_auth.lite_auth_key`） | 不校验固定哈希 |
| `amdaemon.exe` | 离线核对初始化请求常量，**不会运行该程序** | 不校验固定哈希 |
| `Sinmai_Data/Managed/Assembly-CSharp.dll` | 由只读分析工具提取本地通信参数，**不会运行** | `47218d1a44be62a21a6d100069f2a66f742e2d3b84ea14d32926bbe892d8c2df` |
| `Sinmai_Data/Managed/ChimeLib.NET.dll` | 扫码桥接依赖组件 | `12c4bb0515dedc1678d189ffbb47bb6247c0c56b9235b0c6e9da0bd8f79b865d` |
| `Sinmai_Data/Plugins/chimelib_dll.dll` | 扫码桥接原生通信库 | `48b91e2e794e6c6725fcc011040f703db60727f068bbbbdfaa3f145fc371697e` |

## 2. 按所选曲目按需读取的资源（仅成绩工作台需要）

只读取本次实际选中曲目的对应文件，不要求一次性补齐整套素材：

- **曲目信息与谱面（必选）**：
  - 基础与更新曲目：`Sinmai_Data/StreamingAssets/<A000 / A021 / N011 / N021 / N031 等>/music/musicXXXXXX/Music.xml` 与 `XXXXXX_0N.ma2`
  - 追加曲目：`option/<追加包目录>/music/musicXXXXXX/Music.xml` 与 `XXXXXX_0N.ma2`（按目录名倒序优先检索）
  - 用途：核对曲目 ID、难度物量（`T_REC_ALL`）及分项音符数量。
- **歌曲音频（仅「自适应等待」需要；使用「自定义等待」可不提供）**：
  - 基础与更新曲目：`Sinmai_Data/StreamingAssets/<A000 / A021 / N011 / N021 / N031 等>/SoundData/musicYYYYYY.awb`
  - 追加曲目：`option/<追加包目录>/SoundData/musicYYYYYY.awb`
  - 说明：`YYYYYY` 取自对应 `Music.xml` 的 `cueName/id`；程序只读 AFS2/HCA 文件头采样时长，不解码播放音频。

## 3. 最小目录结构示例

若只保留本工具实际会读取的最小文件集，按如下结构放入软件根目录的 `sdgb-deps/` 或任意外部 `Package/` 目录均可：

```text
sdgb-deps/   (或外部 Package/)
├── config_common.json
├── amdaemon.exe
├── Sinmai_Data/
│   ├── Managed/
│   │   ├── Assembly-CSharp.dll
│   │   └── ChimeLib.NET.dll
│   ├── Plugins/
│   │   └── chimelib_dll.dll
│   └── StreamingAssets/
│       └── A000/
│           ├── music/musicXXXXXX/
│           │   ├── Music.xml
│           │   └── XXXXXX_0N.ma2
│           └── SoundData/          (仅自适应等待需要)
│               └── musicYYYYYY.awb
└── option/                         (仅追加曲目需要)
    └── <追加包目录>/
        ├── music/musicXXXXXX/...
        └── SoundData/musicYYYYYY.awb
```

## 4. 不需要的文件

`Sinmai.exe`、场景/贴图/AssetBundle、背景视频（`MovieData`）、`*.acb` 及其他游戏运行时素材均不需要；若仅使用「本地存档中心」或「成绩图识别」，未配置 `Package` 目录也可直接打开软件。

---

> 以上仅说明本工具的代码读取依赖。本仓库与发行包不提供、不分发任何游戏程序或素材，请仅在合法且取得必要授权的环境中使用自有资源。
