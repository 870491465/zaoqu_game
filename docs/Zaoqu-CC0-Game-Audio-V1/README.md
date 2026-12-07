# 造趣通用音效 · CC0

8 个 MP3 按约定文件名保存。授权以各素材原页标明的 CC0 1.0 为准。音效来自 Freesound 公开高清试听版，原作者提供的初始格式可在原页查看。

| 文件 | 用途 | 解码时长 | 素材 / 作者 |
| --- | --- | ---: | --- |
| `btn_click.mp3` | 按钮轻点 | 0.086 s | [Wooden Click](<https://freesound.org/people/BenjaminNelan/sounds/321083/>) / BenjaminNelan |
| `popup_open.mp3` | 弹窗打开 | 0.331 s | [UI Panel Slide In](<https://freesound.org/people/Qvantor/sounds/878250/>) / Qvantor |
| `select_item.mp3` | 选中方块或拾起拼图 | 0.244 s | [UI Cute Select Major 6th](<https://freesound.org/people/plasterbrain/sounds/396193/>) / plasterbrain |
| `match_combo.mp3` | 单次合成或消除 | 0.149 s | [Bubble_Pop](<https://freesound.org/people/arttim/sounds/733264/>) / arttim |
| `item_bomb.mp3` | 炸弹、提示或刷新道具确认 | 1.659 s | [Puff Boom](<https://freesound.org/people/saangosu/sounds/815438/>) / saangosu |
| `coin_fly.mp3` | 金币或积分到账 | 0.697 s | [Coin Collect](<https://freesound.org/people/Qvantor/sounds/878612/>) / Qvantor |
| `level_win.mp3` | 过关结算 | 1.588 s | [GASP_Chimes_Success_2.wav](<https://freesound.org/people/Rob_Marion/sounds/541981/>) / Rob_Marion |
| `bgm_main.mp3` | 玩法页循环音乐 | 21.333 s | [Mysterious But Happy Synth Pluck Loop](<https://freesound.org/people/deadrobotmusic/sounds/635040/>) / deadrobotmusic |

## 给音效调整工具

- 文件名对应游戏事件，格式和声道可由工具按目标项目转换。机器可读的来源、授权、时长及 BGM 循环点在 sources.json。
- match_combo 是一次短泡泡。连击可从原调开始，每次升 1 个半音，起测上限 +5，连击结束后回到原调。一次事件包含多块棋子时可只触发一次。
- item_bomb 用的是卡通轻爆。炸弹保留冲击，提示或刷新可把这一条缩短并降增益。
- coin_fly 在金币到达计数器时触发。批量奖励可以把多枚金币合成一次声响。
- bgm_main 把 90 BPM 的 4 小节乐句尾音折回开头，再排成 8 小节。解码后的循环区间为 0 到 940800 采样点（结束点不包含），采样率 44100 Hz。MP3 循环效果取决于播放器是否正确处理编码填充。若目标运行时在循环处停顿，可由工具先解码再输出 WAV 或 OGG，并复查循环点。
- 背景音乐与音效的响度可分别调整。素材初始峰值差异保留，以便工具按项目处理。手机实机听感待验收。
