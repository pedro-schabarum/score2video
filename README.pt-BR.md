# score2video (pt-BR)

Transforma uma **partitura em MusicXML** e uma **gravação em áudio** em um **vídeo de partitura animada**:
a página gravada com um cursor que acompanha a música e o compasso atual destacado.

Sem IA. A partitura é gravada pelo [Verovio](https://www.verovio.org), os tempos vêm da própria
partitura e o vídeo é codificado com o ffmpeg.

## Uso rápido

```bash
pip install -e .            # precisa do ffmpeg no PATH
score2video info examples/scale.musicxml
score2video render examples/scale.musicxml gravacao.mp3 -o saida.mp4
```

Para conferir a aparência e a sincronia em um quadro só: `--preview 12.5 -o quadro.png`.

## Sincronia com uma gravação real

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
