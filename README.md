# Judgment Transfer for Lenovo ThinkEdge SE100

**ソリファン合同会社（SOLIFAN）**　｜　[English](README_en.md)　｜　[開発者向けQ&A](FAQ_ja.md)　｜　[システム構成図](ARCHITECTURE_ja.md)

## 担当者の暗黙知を、社の財産に。

Judgment Transfer は、手順書と担当者の経験をもとに、業務要件の整理を支援します。手順書や案件資料を登録すると、機内AIが判断の根拠を探し、資料だけでは決められない点を担当者に質問します。

担当者が普段の判断を言葉で補い、責任者が条件を承認します。**同じ案件で補足の前後を比べる**と、どの説明で対応が変わったか、どこに人の確認が必要かが分かります。社内ネットワークの中で、業務をどこまで自動化できるかを検証できます。

## どちらも18,600円。なぜ、片方だけを上長に回せるのか。

2人の宿泊明細には、いずれも「全額精算済」とあります。経費担当者が確かめていたのは、**申請者本人がいくら立て替え、決済を終えたか**でした。

| 申請者 | 明細から分かること | 元の手順 | 担当者の補足を承認した後 |
| --- | --- | --- | --- |
| 麗 登さん | 本人名義で18,600円を決済済み | 領収書の宛名を経費担当者に確認 | **書類確認完了・上長承認待ち** |
| 永 愛さん | 本人の決済名義と支払額の記載がない | 支払明細の追加を依頼 | 支払明細の追加を依頼 |

4人の申請で対応が変わるのは麗さんだけです。経費精算の可否は、引き続き上長が判断します。

[4人の申請を1ページで見る（PDF）](app/web/demo/jp-travel-stage-guide.pdf)　·　[業務委託契約と請求書でも確かめる](README_ja.md#invoice)

## SE100で、どの処理を担うのか

Lenovo ThinkEdge SE100 のCPU上で、OpenVINO GenAI を使って Qwen2.5-7B-Instruct（INT4）を実行します。資料の読み取りから、承認した条件の適用、原本と履歴の保存までをSE100内で行います。

| 処理 | 役割 |
| --- | --- |
| 機内AI | 手順書から根拠の候補を選び、案件情報を読み取り、判断条件を提案します。 |
| 原文との照合 | Judgment Transfer が引用箇所を原本と照らし合わせ、資料間の不一致や担当者に確認する点を示します。 |
| 承認後の判定 | ルールエンジンが承認済みの条件を適用します。判定記録から、使った条件の版と原本をたどれます。 |

## Google Cloud版との使い分け

Google Cloud版とSE100版は、手順書と担当者の説明から根拠のある判断条件を整理し、責任者の承認後、同じ案件で補足前後の判断を比較するという共通の設計に基づいています。Google Cloud版では資料の確認にVertex AI上のGeminiを利用します。SE100版では資料の読み取りから承認済み条件の適用、原本・履歴の保存までをSE100内で行います。

[Google Cloud版の公開リポジトリ](https://github.com/solidfdn/judgment-transfer/blob/main/README_ja.md) · [Google Cloud版の開発記録](https://www.solid-fdn.co.jp/readinessops/judgment-transfer-development.html) · [導入のご相談](README-SE100-Application-JA.md)

## 公開資料

| 目的 | 日本語 | English |
| --- | --- | --- |
| 業務への活用を知る | [活用例とサンプル資料](README_ja.md) | [Use cases and samples](README_en.md) |
| 画面の流れを追う | [操作ガイド](README-SE100-Workspace-JA.md) | [Walkthrough](README-SE100-Workspace-EN.md) |
| 処理の仕組みを調べる | [システム構成図](ARCHITECTURE_ja.md) | [Architecture](ARCHITECTURE.md) |
| 実機での検証内容を読む | [検証結果](VERIFICATION_ja.md) | [Verification](VERIFICATION.md) |

[アプリケーション](app/)　·　[検証コード](acceptance-54/)　·　公開版 `1.0.98-se100.54`

**[導入のご相談](README-SE100-Application-JA.md)**　対象業務に合わせた活用方法と導入構成を、ソリファン合同会社が個別にご案内します。
