YouTube Studio ミッドロール自動設定 v4.8（macOS Chrome）

v4.6で実機成功した DOM方式 (native_value_setter_with_input_change) をそのまま使用します。
ユーザー実機で確認済み: 10候補のうち既存1件スキップ + 新規9件、保存なしで検証成功。
重要: DOM方式での保存後の永続化確認はまだ実機で未確認です。

【1. 現在の動画を最後まで／保存なし】
Chromeで現在の動画のミッドロール編集画面を最前面にしてください。
すでに追加した10候補は --skip-existing でスキップします。

python3 youtube_studio_native_batch.py --current-editor --method type \
  --input-style dom --slots 0 --max-slots 180 --start-sec 20 \
  --interval 20 --skip-existing --settle-delay 2.5

動画時間が取得できないときは --duration 00:09:26 のように正確な長さを追加してください。
※ --slots 0 は動画の長さに合わせて候補を生成する指定です。
全時刻を確認した後、YouTube Studioで手動保存し、画面を再度開いて残っているか確認してください。

【2. 一覧から1本だけ、保存と永続照合を試験】
現在の未保存変更を先に整理し、ChromeでYouTube Studioの動画一覧を開いてください。
まず一覧をプレビューします:
python3 youtube_studio_native_batch.py --list-preview --video-from 6 --video-to 6

対象が正しければ1本だけ:
python3 youtube_studio_native_batch.py --list-batch --video-from 6 --video-to 6 \
  --method type --input-style dom --slots 0 --max-slots 180 \
  --start-sec 20 --interval 20 --skip-existing --settle-delay 2.5 \
  --dom-batch-confirmed --save

ここでは --no-reopen-verify を付けません。保存後に同じ動画の編集画面を再訪し、
既存と追加後の全時刻が残っているか照合します。失敗時は次の動画へ進みません。
動画番号は一覧の並び順依存です。6本目は一例なのでプレビューで必ず確認してください。

【3. 1本の保存後の永続照合まで成功した場合に複数本】
例: 一覧の7〜9本目（3本）
python3 youtube_studio_native_batch.py --list-preview --video-from 7 --video-to 9
python3 youtube_studio_native_batch.py --list-batch --video-from 7 --video-to 9 \
  --method type --input-style dom --slots 0 --max-slots 180 \
  --start-sec 20 --interval 20 --skip-existing --settle-delay 2.5 \
  --dom-batch-confirmed --no-reopen-verify --save

--no-reopen-verify は保存完了UIだけを確認して一覧に戻るため、
上記2の永続照合より保証が弱いです。保存後の手動確認を推奨します。
--no-reopen-verify を外せば毎動画で再訪・全時刻照合します。

【注意】
実行中はChromeのタブ・入力欄をクリックしたり、録画開始などでフォーカスを変えないでください。
不正な00:00:00行や編集中の誤入力が残っていたら、先に手動で整理してください。
DOMによる合成イベントはYouTube Studioの将来の更新で動作が変わる可能性があります。
広告スロットを20秒間隔で置いても、実際の広告配信・収益の増加は保証されません。


【v4.8 追加】8分未満・ミッドロール管理ボタンなしをスキップして続行
YouTube公式ヘルプは「収益化された8分以上の動画」がミッドロール対象と説明しています。
短い動画の時間も動画一覧で読み取れるように修正しました。
--skip-unavailable-midroll を指定した一覧処理では:
- 一覧で8分未満と表示された動画は編集せずスキップ（8:00ちょうどはスキップ対象外）
- 管理ボタンが見つからない場合は6秒間リトライしてから、診断JSONを保存してスキップ
- 見つからない理由（収益化設定・動画の状態・ロード遅延など）は確定しないため「管理ボタンなし」と記録
- スキップした動画は保存済み扱いにしません。作業履歴.jsonlに記録します
- スキップ時はミッドロールのチェックボックスを一切変更しません
- 通常の動画は従来どおり DOM入力→検証→保存→一覧復帰します
- このオプションなしでは従来の安全停止動作を維持します

例：一覧の9〜18本目を処理（まず --list-preview で並び順を確認）
python3 youtube_studio_native_batch.py --list-preview --video-from 9 --video-to 18
python3 youtube_studio_native_batch.py --list-batch --video-from 9 --video-to 18 \
  --method type --input-style dom --slots 0 --max-slots 180 \
  --start-sec 20 --interval 20 --skip-existing --settle-delay 2.5 \
  --dom-batch-confirmed --no-reopen-verify --skip-unavailable-midroll --save

重要：一覧の並びが変わったときは動画番号も変わります。必ずプレビュー確認。
1本ずつ保存後の永続照合を行う場合は --no-reopen-verify を外します。
診断JSONがユーザーのMacに保存されるため、管理ボタンがない理由を詳しく調べるときはそのJSONを送ってください。
