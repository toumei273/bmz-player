# BMZ 7K / 14K Mix（Windows）

同じ曲の7K・14K譜面を指定した小節で切り替え、スコアとゲージを引き継いで演奏できます。切り替えの3秒前から次のモードを表示します。音楽を続けたまま、ノーツのない猶予区間で次のスキンにフェードします。

## 起動

1. Windows に BMZ Player をインストールし、7K・14K のスキンとキー配置を設定します。ランチャーは通常のインストール先とユーザープロファイルを参照します。
2. このブランチのルートで `cargo build --locked --release -p bmz-player` を実行します。ビルド環境は [BMZの開発手順](../../docs/development.md) を参照してください。
3. このディレクトリに `player` フォルダーを作り、`target/release/bmz-player.exe` を入れます。同じビルドに対応する FFmpeg の共有 DLL もこのフォルダーに配置します。
4. このディレクトリで `py -3.11 mix_player.py` を実行します。Python 3.11 以降と Tk が必要です。初期選択のデモは #004 で14K、#008 で7Kに戻ります。

## 自分の譜面で遊ぶ

同じ音源・小節進行の7Kと14Kを選びます。小節番号は BMS の #000 が基準です。猶予は 0.5・1・2 小節から選べます。猶予中と、その直後の500 msに判定が来るキー音は自動演奏します。書庫から選ぶ場合は 7-Zip を使用します。

音声出力は BMZ の設定を引き継ぎます。Windows で選択中のスピーカーやヘッドホンに直接出したい場合は「Windows の既定出力（共有）」を選びます。各回の合成譜面とスコアデータは一時フォルダーに保存され、終了時に削除されます。

```powershell
py -3.11 mix_player.py demo/7k.bme demo/14k.bme --switch 4 --switch 8 --grace 0.5 --auto
```

## テストとランチャーのビルド

```powershell
py -3.11 -m unittest discover -s tests
py -3.11 -m PyInstaller 7K14K-Mix.spec
```

実行ファイルの作成には PyInstaller を使用します。`dist/7K14K-Mix.exe` の隣に `player/` と `demo/` を配置して起動してください。付属のデモ譜面と音源は `scripts/create_demo.py` で再生成できます。
