# score2video (pt-BR)

[![CI](https://github.com/pedro-schabarum/score2video/actions/workflows/ci.yml/badge.svg)](https://github.com/pedro-schabarum/score2video/actions/workflows/ci.yml)

Transforma uma **partitura em MusicXML** e uma **gravação em áudio** em um **vídeo de partitura animada**:
a página gravada com um cursor que acompanha a música e o compasso atual destacado, ou um estilo
cinematográfico em que cada nota acende quando soa, sobre a sua arte.

Sem IA. A partitura é gravada pelo [Verovio](https://www.verovio.org), os tempos vêm da própria
partitura e o vídeo é codificado com o ffmpeg.

![demo](docs/demo.gif)

<sub>*Flammen* (piano), estilo cinematográfico com `--intro 3 --reveal pop --glow 2`, sincronizado com a gravação. Partitura e arte do autor. Mudanças: [CHANGELOG](CHANGELOG.md).</sub>

## Uso rápido

```bash
pip install -e .            # precisa do ffmpeg no PATH
score2video info examples/scale.musicxml
score2video render examples/scale.musicxml gravacao.mp3 -o saida.mp4
```

Para conferir a aparência e a sincronia em um quadro só: `--preview 12.5 -o quadro.png`.

### Estilo cinematográfico

`--style cinematic`: fundo com a arte da obra desfocada e escurecida (vinheta, zoom lento, grão leve),
pautas a 50%, cada nota surge no ataque com brilho quente que decai para branco-gelo, luz dourada
percorrendo as pautas, crossfade de 0,6 s entre telas (um sistema por tela) e fade in/out. Fonte
IM Fell English (incluída, licença OFL).

```bash
score2video render partitura.musicxml gravacao.mp3 --style cinematic \
    --background arte.png --title "Flammen" --subtitle "para piano" --author "Pedro Schabarum" \
    --anchors anchors.json
```

Sem `--background` é gerado um fundo escuro esfumaçado.

Ajustes do estilo:

- `--reveal wipe` (padrão): a nota surge numa varredura suave da esquerda para a direita, bom para música lenta e fluida.
- `--reveal pop`: cada nota surge inteira no ataque, dá mais ataque a músicas rítmicas.
- `--intro S`: cartão de abertura de S segundos: título grande sobre a arte, que depois desliza para o topo (e o autor para o rodapé) enquanto as pautas surgem e a música começa (o vídeo fica S segundos mais longo).
- `--outro S` e `--credit "linha"`: cartão de encerramento de S segundos: a partitura some, título e autor deslizam de volta ao centro e as linhas de crédito (repita `--credit` para várias) aparecem antes do fade para o preto.
- `--glow N`: intensidade do brilho. `1` é o padrão, `2` ou mais faz cada nota "estourar" em branco-quente com halo maior, `0` desliga. O halo de cada nota nunca é cortado pela revelação.

### Rolagem

Em vez de telas que trocam, a peça inteira pode virar uma linha só:

- `--layout scroll`: a linha corre sem parar e a música é lida a cerca de um terço da tela. O movimento é suavizado e desacelera e para junto com a gravação (rit., fermatas).
- `--layout slide`: a linha fica parada enquanto a música atravessa a tela; perto da borda direita ela desliza para a esquerda em menos de um segundo e o trecho continua logo depois da clave.

Nos dois, a clave e a armadura ficam fixas na borda esquerda (a armadura acompanha as mudanças) e a música se apaga logo antes delas. No estilo cinematográfico cada nota surge esmaecida um pouco antes de soar e acende no ataque: `--ahead SEGUNDOS` define quanto antes (padrão 2 na rolagem e 0 nas páginas; `0` faz a nota surgir só quando soa, um valor grande mostra a linha inteira). `--auto-layout` e `--systems-per-page` não se aplicam.

### Vídeo vertical (Reels, Shorts, TikTok)

```bash
score2video render partitura.musicxml gravacao.mp3 --style cinematic --layout stack \
    --size 1080x1920 --intro 2 --from 0:20 --to 0:50
```

- `--layout stack` (cinematográfico): sistemas um embaixo do outro, o que está tocando logo abaixo do título e os próximos embaixo; a pilha sobe quando a música passa para o sistema seguinte (no mesmo tempo da troca de página, então espera notas longas) e o sistema que ficou para trás se apaga.
- `--from` / `--to` usam só um trecho da gravação (`70`, `1:10` ou `1:10.5`); a música entra e sai com fade no corte, e `--intro` / `--outro` continuam adicionando os cartões.
- Em vídeo vertical o `--scale` padrão segue a largura e é um pouco menor, para caberem uns três compassos por sistema; títulos que não cabem encolhem.
### Partituras orquestrais: `reduce`

Uma grade não cabe na tela. O `reduce` escreve uma redução para filmar:

```bash
score2video reduce grade.musicxml --pdf revisao.pdf     # -> grade.reduction.musicxml + .mei
score2video sync grade.reduction.mei gravacao.mp3
score2video render grade.reduction.mei gravacao.mp3 --anchors grade.reduction.anchors.json --style cinematic
```

- **Melodia sobre um piano.** A melodia é escolhida compasso a compasso e vai para uma pauta própria, com o nome do instrumento que a toca; o resto vai para as duas pautas do piano por linhas reais (a linha fica na mesma pauta enquanto o registro deixa; dobras da melodia saem; no máximo duas vozes por pauta).
- **Blocos.** Onde um grupo toca junto (um coral, um tutti no mesmo ritmo) ninguém é melodia: dois sistemas de piano quando o trecho tem dois grupos a uma oitava ou mais um do outro, um sistema de três pautas para um grupo só, dobrado, em duas oitavas ou mais, e um piano no resto.
- **Camadas.** Um clímax com várias famílias em ritmos diferentes vira um piano expandido de quatro pautas por altura; as linhas de cada família se separam onde ficam a uma quinta ou mais.
- **Harpa ou piano** ficam numa pauta dupla só deles, com as notas como escritas (inclusive vozes que passam de uma mão para a outra). Quiálteras, apojaturas, dinâmicas e reguladores ficam.
- Cada tipo de trecho começa um sistema novo, e as pautas vazias somem no PDF e no vídeo (layout de páginas). Um sistema alto faz o estilo cinematográfico diminuir a notação até caber.

O `.mei` é o que vai para o `render`: ele marca as pautas que podem sumir. O `.musicxml` abre no MuseScore para correções; o `--pdf` grava com todos os compassos numerados, para revisar.

## Sincronia com uma gravação real

### Sincronia automática

Em vez de medir os anchors na mão, a ferramenta os encontra: detecta os ataques das notas na gravação
(fluxo espectral, sem aprendizado de máquina) e os casa com os ataques da partitura, deixando o
andamento variar de forma suave, então ritardando e fermatas são acompanhados:

```bash
score2video sync partitura.musicxml gravacao.mp3 -o anchors.json    # gera e permite conferir
score2video render partitura.musicxml gravacao.mp3 --auto-sync      # ou acha os anchors ao renderizar
```

O `sync` mostra quantos ataques casaram, quando vem a primeira nota e o maior desvio do andamento
escrito, e avisa se muitos ficaram sem par. Também grava uma página de relatório,
`partitura.sync.html` (`--report CAMINHO`, `--no-report`): um gráfico de quanto cada ataque fica
adiantado ou atrasado em relação a um andamento constante (ouvido ou não), a velocidade contra o
andamento escrito e a lista dos trechos que valem conferir, cada um com o tempo para olhar com
`render --preview`. Em 46 gravações de piano do MAESTRO esses trechos cobriram 14% do tempo e
concentraram os erros (mediana de 201 ms dentro deles, 16 ms fora). Só ficam os anchors que os demais não reproduzem dentro de `--tolerance`
(30 ms). Acompanha ritardando gradual, acorde final segurado e fermata no meio da peça (quando o próximo
ataque vem segundos depois). No *Flammen* (áudio do MuseScore, com *morendo*) o resultado ficou a
até ~55 ms dos anchors medidos na mão, quase sempre 25 ms depois, que é onde a nota do piano
realmente começa a soar. `examples/make_rubato.py` gera uma peça de teste e uma gravação tocada
com accelerando, ritardando e fermata de 3 s, e os testes conferem que cada ataque é achado em até
60 ms.

Em gravações reais a sincronia é medida com os scripts de [eval/](eval/README.md): 32 execuções de
piano do MAESTRO (com o alinhamento nota a nota da ASAP: mediana das medianas de 17 ms, 71% dos
ataques a menos de 100 ms, acorde final a menos de 50 ms em 23) e os corais do Bach10 (violino, clarinete, saxofone e fagote: mediana de 63 ms). Peças densas e com muito rubato (Chopin op. 10
n.º 12, Rachmaninoff) ficam perto de 100 ms, e mais de dez notas seguidas que o detector não ouve
podem fazer o casamento escorregar; o relatório aponta esses trechos, e âncoras na mão resolvem.
Abra o relatório, ou confira alguns quadros com `--preview`, antes de renderizar a peça inteira.


| Situação | Opção |
|---|---|
| O áudio começa com silêncio | `--offset 1.2` |
| A gravação inteira é mais lenta ou rápida que a partitura | `--fit` |
| Rubato, ritardandos, mudanças de andamento | `--anchors anchors.json` |

O arquivo de âncoras fixa compassos em instantes do áudio (compassos contados a partir de 1, na ordem
de execução); entre as âncoras o cursor é interpolado linearmente:

```json
[
  {"measure": 1, "time": 0.40},
  {"measure": 9, "time": 17.25},
  {"end": 41.50}
]
```

Documentação completa, limitações e desenvolvimento: veja o [README em inglês](README.md) e o
[roadmap](docs/ROADMAP.md).

## API Python

A linha de comando é uma camada fina sobre `score2video.api`, que um programa (um worker web, um
notebook) chama direto: caminhos e opções simples entram, objetos saem, nada é impresso.

```python
from score2video import api

result = api.sync("obra.musicxml", "obra.mp3", progress=print)  # progress(etapa, fração)
score = api.load_score("obra.musicxml")
dados = api.report_data(score, result)  # o relatório do sync como dados JSON
tempos = api.note_times(score, result.anchors)  # id do elemento -> segundo do áudio

opcoes = api.RenderOptions.from_dict({"style": "cinematic", "title": "Obra"})  # = flags do render
api.render(
    "obra.musicxml",
    "obra.mp4",
    audio="obra.mp3",
    anchors=result.anchors,
    options=opcoes,
    progress=print,
    cancel=lambda: False,
)
```

- `RenderOptions` tem um campo por flag do `render` (um teste mantém os dois iguais); `from_dict` e
  `to_dict` convertem de e para JSON, recusando chaves desconhecidas e opções incompatíveis.
- `render(..., cancel=fn)` confere `fn()` entre os quadros; se der verdadeiro, o render para, o
  ffmpeg é encerrado, o arquivo incompleto é apagado e sai `api.Cancelled`.
- `anchors_from_json`, `anchors_to_json` e `validate_anchors` tratam âncoras sem arquivo.
- Os ids dos elementos vêm de um checksum do arquivo: o mesmo arquivo dá os mesmos ids em
  qualquer processo, então a página desenhada por um e os tempos calculados por outro batem.
- `api.info`, `api.preview` e `api.reduce` espelham os outros comandos.
