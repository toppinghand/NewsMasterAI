# CC-CEDICT 中英新闻词表

`news-zh-en.tsv.gz` 源自 CC-CEDICT 编辑团队与贡献者维护、MDBG 发布的 2026-11-30 词典。原 CEDICT 为 Paul Andrew Denisowski 于 1997–1998 年创建。本项目将传统字和简化字映射到短英文释义，移除了拼音、长定义及部分消歧信息，按词形排序后压缩。该派生数据仍按 CC BY-SA 4.0 分发。完整许可在同目录的 `CC-BY-SA-4.0.txt`。数据许可适用于词表；引入词表没有更改项目其他代码的许可。

[CC-CEDICT 项目与贡献者](https://cc-cedict.org/wiki/) · [官方源文件下载页](https://www.mdbg.net/chinese/dictionary?page=cedict) · [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)

原始 gzip 的 SHA-256 为 `1d567b7523d9f8cdb71da33764ba541e3687f1804a1831687e1c8bbddd45ae4e`，派生 gzip 为 `a5d2f3b80a65c8ab95304abe24568eb0311bf5fe405b208d01ea78f170c88ecf`。派生词表保留每个词条前面至多三个短释义，按词典的义项与同义词分隔符拆分。可用 `scripts/build_news_lexicon.py` 对相同源文件重建。服务运行期间仅加载随附的本地词表。
