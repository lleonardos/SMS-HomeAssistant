# SMS PowerView para Home Assistant

Integração para nobreaks **SMS (Legrand)** com módulo Wi‑Fi, lendo as medições pela
mesma API local que o aplicativo *SMS PowerView Mobile* usa
(`https://<ip-do-nobreak>/sms/mobile/`). Tudo acontece na sua rede: nada passa pela
nuvem do fabricante.

> **Estado: experimental.** O protocolo foi levantado a partir do aplicativo e
> confirmado num SMS Premium 1800 (módulo "UPS Wi‑Fi"): login, leitura e todos os
> sensores abaixo. Outros modelos podem informar medidores diferentes — a
> [sonda](#sonda) mostra o que o seu responde. Projeto independente, sem vínculo com a
> SMS ou a Legrand.

## O que ela cria

Um dispositivo por nobreak. Num SMS Premium 1800:

| Entidade | Tipo | Observação |
| --- | --- | --- |
| Tensão de entrada, Tensão de saída | sensor (V) | com mínimo e máximo como atributos |
| Nível da bateria | sensor (%) | classe bateria |
| Potência de saída | sensor (%) | carga na saída |
| Temperatura | sensor (°C) | |
| Frequência de saída | sensor (Hz) | |
| Tipo | sensor de diagnóstico | por exemplo "UPS Line Interative" |
| Rede elétrica | sensor binário | ligado = há energia da rede |
| Carga da bateria | sensor binário | ligado = carregando |
| Potência elevada | sensor binário | ligado = sobrecarga |
| Nobreak, Teste, Boost, Bypass | sensor binário | valor que o equipamento informa |
| Alerta 24h, Módulo Wi‑Fi, LED RGB | sensor binário de diagnóstico | |

Os sensores são criados a partir do que o nobreak responde, então a lista varia por
modelo: medidores e estados que a integração não conhece aparecem com o nome que o
equipamento informa.

### Comandos

A integração só lê, a não ser quando você aperta um destes botões:

| Botão | O que envia | Observação |
| --- | --- | --- |
| Teste de bateria (10 s) | teste rápido | recusado sem rede, com a saída desligada ou em bypass |
| Teste até bateria baixa | teste até a autonomia baixa | **desativado por padrão**; mesmas condições |
| Cancelar teste de bateria | interrompe um teste | |
| Beep | comando "beep" do aplicativo | |

Nada é enviado sozinho: cada toque gera um único pedido, que não é repetido se a conexão
falhar. Os comandos de desligamento que o aplicativo tem (desligar o nobreak, desligar e
religar) **não** fazem parte da integração, e o cliente recusa qualquer outro código.
Agendamentos e LED RGB também ficaram de fora: agendar é trabalho das automações do Home
Assistant, e o Premium 1800 informa que não tem LED RGB.

Os comandos foram levantados no aplicativo e testados contra um nobreak simulado. Em
equipamento real, confira primeiro o Beep.

## Instalação

**HACS** (repositório personalizado): HACS → menu ⋮ → *Repositórios personalizados* →
informe o endereço deste repositório, tipo *Integração* → instale **SMS PowerView** →
reinicie o Home Assistant.

**Manual:** copie a pasta `custom_components/sms_powerview` para
`<config>/custom_components/sms_powerview` e reinicie o Home Assistant.

Testada no Home Assistant 2026.11. O mínimo declarado é 2025.8 (versões mais antigas não
foram testadas).

## Configuração

*Configurações → Dispositivos e serviços → Adicionar integração → SMS PowerView.*

| Campo | O que informar |
| --- | --- |
| Endereço | IP ou nome do nobreak, por exemplo `192.168.1.50`. A conexão é sempre HTTPS. |
| Usuário / Senha | Uma conta do painel web do nobreak. |
| ID do dispositivo | Opcional. Identifica o Home Assistant perante o nobreak; em branco, é gerado. |
| Código | Opcional. Só se a sua conta exigir um código no login. |

Recomendações:

- Se só quiser as leituras, crie no painel do nobreak um usuário só para o Home
  Assistant (*Usuários → Novo*, perfil *Básico*). Os botões de comando provavelmente
  exigem perfil *Administrador*: sem permissão, o botão mostra um erro e nada acontece.
- Reserve um IP fixo para o nobreak no roteador.
- Use nesse usuário uma senha só com letras e números. O login viaja como parâmetro
  de URL e não se sabe como o firmware trata caracteres especiais.

Nas opções da integração dá para mudar o intervalo entre leituras (padrão: 30 s); a
integração é recarregada ao salvar.

## Segurança

- O módulo Wi‑Fi usa um certificado próprio de cada equipamento, que nenhum sistema
  reconhece. Na configuração a integração guarda a impressão digital (SHA‑256) desse
  certificado e passa a aceitar **somente** ele. Se o certificado mudar, ela para e
  pede autenticação de novo.
- A API do aplicativo recebe usuário e senha como parâmetros da URL do login (dentro
  do HTTPS). Por isso a integração nunca escreve URLs no registro nem no diagnóstico.
- A senha fica guardada na entrada de configuração do Home Assistant, como em qualquer
  integração local com login.
- O arquivo de diagnóstico mascara usuário, senha, token e número de série.

## Sonda

`tools/sonda_powerview.py` confere, direto no seu nobreak, o que a integração supõe.
Só usa a biblioteca padrão do Python, faz **um** login e nenhum comando:

```
python tools/sonda_powerview.py 192.168.1.50
```

Ela pede usuário e senha no terminal (a senha não aparece), mostra os medidores e
estados encontrados e grava o resultado em `amostras/` — sem senha, token, usuário ou
número de série. Essa pasta está no `.gitignore`. Se o login for recusado, a sonda
para; confira a senha antes de repetir e, se estiver certa, tente uma vez com
`--formato form`.

## Desenvolvimento

```
python -m unittest discover -s tests -t .
python -m ruff check .
```

Os testes do cliente (`api.py`) e da sonda rodam sem o Home Assistant instalado.

`tests/ha/smoke.py` exercita a integração inteira (fluxo de configuração, sensores,
opções, reautenticação, reconfiguração, diagnóstico e descarregamento) dentro de um Home
Assistant de verdade, contra um nobreak falso (`tests/ha/mock_ups.py`). Com Docker, a
partir da raiz do projeto, no PowerShell:

```
docker run --rm --entrypoint python -e PYTHONDONTWRITEBYTECODE=1 -v "${PWD}/custom_components:/config/custom_components:ro" -v "${PWD}/tests/ha:/smoke:ro" -w /config ghcr.io/home-assistant/home-assistant:2026.11.1 /smoke/smoke.py
```

## Solução de problemas

- **"O nobreak recusou o login"**: confira usuário e senha entrando no painel web
  (`http://<ip>`). A integração faz uma tentativa por envio do formulário.
- **"Sem resposta do nobreak"**: confirme que a porta 443 responde a partir do Home
  Assistant.
- Para relatar um problema, anexe o diagnóstico da integração (já vem mascarado).
