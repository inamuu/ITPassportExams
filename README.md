# ITパスポート過去問クイズ

`pdf/` 配下の IT パスポート公開問題 PDF から、GitHub Pages で配信できる静的クイズサイトを生成するリポジトリです。

## 構成

- `site/`: GitHub Pages で配信する静的サイト
- `site/data/questions.json`: 出題データ
- `site/assets/questions/`: 問題画像
- `scripts/generate_dataset.py`: PDF から問題画像と JSON を生成するスクリプト
- `.github/workflows/deploy.yml`: GitHub Pages デプロイ

## 公開方法

1. GitHub リポジトリの `Settings > Pages` で `Build and deployment` を `GitHub Actions` にする
2. `main` ブランチへ push する
3. Actions の `Deploy GitHub Pages` 完了後に公開 URL へアクセスする

## データ再生成

macOS 上で以下を実行します。

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r scripts/requirements.txt
python scripts/generate_dataset.py
```

補足:

- 問題 PDF は画像ベースなので、`Vision` OCR と `PDFKit` を使って抽出しています
- サイト内の解説は、問題文 OCR を元にした簡易説明です。公式解説ではありません
