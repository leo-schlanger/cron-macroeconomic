# Cron macroeconomic

Agregador de RSS macro/cripto. Produção: `main_cloud.py` no servidor (`/opt/cron-macroeconomic`), Postgres via `DATABASE_URL`. Deploy não é automático: copiar os ficheiros alterados para o servidor. Segredos ficam em `config.env`, fora do git.

## Limpeza (2026-12-26)

O cron só vê o item RSS, não a página. Não usar trafilatura/readability aqui — isso é para HTML completo (Media Cloud faz isso porque descarrega a página; ~80% do HTML não é a notícia).

Antes de gravar: `prepare_text_fields` (script/style fora, boilerplate de feed, teto de tamanho) e `canonicalize_url`. Dedup em três passos: link canónico, hash do título, Jaccard. Números ficam no hash. Se as duas manchetes têm números e os conjuntos diferem, não são a mesma notícia. SimHash/MinHash não compensam nesta janela (centenas de itens); em manchete curta fundem decisões diferentes.

`parse_date` devolve sempre datetime com fuso. Ordenar o feed com `datetime.min` naive rebenta o feed inteiro quando uma data vem com fuso e outra não.

O curator e o `processor.py` passam o corpo por `clean_html`. O score de `scoring.py` não muda: foi calibrado em manchetes reais (out/2026) e já é palavra inteira.
