---
name: workflow
description: Workflow orquestrador-implementador do GreenRAN. Use quando o usuário pedir para "usar o workflow", "delegar implementação", mencionar o par orquestrador/implementador, GLM-5.3 orquestrando com DeepSeek implementando, ou pedir para dividir planejamento e execução entre dois papéis.
---

# Workflow Orquestrador → Implementador

Divisão de papéis do projeto GreenRAN:

- **Orquestrador** = a sessão primária (GLM-5.3, modelo `zai-coding-plan`): entende o objetivo, investiga o estado atual, Decompõe em tarefas, delega, revisa o resultado e decide o próximo passo. NÃO escreve o código da tarefa delegada.
- **Implementador** = subagente `implementador` (modelo `deepseek/deepseek-chat`, arquivo `.opencode/agent/implementador.md`): executa a tarefa delegada e devolve relatório com verificação.

## Pré-requisito (uma vez)

O provedor DeepSeek precisa estar autenticado no opencode:

```
opencode auth login   # escolha deepseek e informe a API key
```

Sem isso, a delegação ao `implementador` falha com erro de provider não autenticado.

## Como operar

1. **Planeje**: investigue o estado real (arquivos, serviços, banco) antes de delegar. Uma delegação sem contexto gera implementação errada.
2. **Delegue** usando a ferramenta de tarefa/subagente com `agent = implementador`. A delegação deve conter:
   - Objetivo em 1 frase
   - Arquivos/serviços envolvidos (caminhos completos)
   - Restrições (o que NÃO tocar)
   - Critério de verificação (como provar que funcionou)
3. **Revise**: leia o relatório do implementador, rode (ou exija) a verificação, e valide contra o objetivo original. Rejeite e re-delegue com correções se necessário.
4. **Integre**: comunique o resultado ao usuário e registre o que mudou.

## Quando NÃO delegar

- Diagnóstico/investigação (o orquestrador faz melhor com contexto acumulado)
- Decisões de desenho do experimento (são do usuário)
- Tarefas de uma linha (custo da delegação > benefício)
