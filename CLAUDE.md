# Cron macroeconomic

Agregador de RSS macro/cripto. Produção: `main_cloud.py` no servidor (`/opt/cron-macroeconomic`), Postgres via `DATABASE_URL`. Deploy não é automático: copiar os ficheiros alterados para o servidor. Segredos ficam em `config.env`, fora do git.

## Limpeza (2026-12-26)

O cron só vê o item RSS, não a página. Não usar trafilatura/readability aqui — isso é para HTML completo (Media Cloud faz isso porque descarrega a página; ~80% do HTML não é a notícia).

Antes de gravar: `prepare_text_fields` (script/style fora, boilerplate de feed, teto de tamanho) e `canonicalize_url`. Dedup em três passos: link canónico, hash do título, Jaccard. Números ficam no hash. Se as duas manchetes têm números e os conjuntos diferem, não são a mesma notícia. SimHash/MinHash não compensam nesta janela (centenas de itens); em manchete curta fundem decisões diferentes.

`parse_date` devolve sempre datetime com fuso. Ordenar o feed com `datetime.min` naive rebenta o feed inteiro quando uma data vem com fuso e outra não.

O curator e o `processor.py` passam o corpo por `clean_html`. O score de `scoring.py` não muda: foi calibrado em manchetes reais (out/2026) e já é palavra inteira.

## Slugs repetidos (2027-01-01)

`slug_pt` e `slug_en` são UNIQUE e vêm do título escrito pela IA. Notícias recorrentes (taxa diária do yuan, 30/12/2026; petroleiros em Ormuz, 16/11/2026) recebem o mesmo título semanas depois e o INSERT derrubava a rodada com `UniqueViolation`. A notícia falhada ficava sem marca e voltava à triagem 2 h depois, onde podia ser descartada.

`save_blog_post` devolve o post existente se o `news_id` já tiver um; se o slug for de outra notícia, acrescenta `-<news_id>` só à língua que colide. Slugs publicados não mudam. Os títulos também podem colidir pelo corte a 100 caracteres. Não trocar por `ON CONFLICT DO NOTHING`: perde o artigo em silêncio.

No curator, um erro ao gravar marca a notícia como `error` e a rodada continua, mas o processo sai com exit 1 no fim (`save_errors`) para o monitor do cron avisar.
