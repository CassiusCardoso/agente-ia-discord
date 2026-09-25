"""Ferramenta para consulta de status de projetos e tarefas no Jira.

Conceito-Chave para a Certificação Oracle:
- Tool Use / Function Calling: O LLM não executa a API diretamente por questões de segurança.
  Em vez disso, ele infere os argumentos e emite um schema de chamada (JSON).
  O runtime (nossa aplicação) intercepta, executa o método com segurança e devolve
  o resultado como 'Observation' para o modelo sintetizar a resposta final.
"""

import time
from typing import Optional
from langchain_core.tools import tool
from src.config import settings
from src.core.metrics import metrics_collector


# Base de dados simulada para desenvolvimento e testes
MOCK_JIRA_ISSUES = {
    "LORENA-101": {
        "summary": "Desenvolvimento do Agente Discord para suporte corporativo",
        "status": "Em Progresso (In Progress)",
        "assignee": "Desenvolvedor IA",
        "sprint": "Sprint 3 - Q3 2026",
        "priority": "Alta"
    },
    "LORENA-102": {
        "summary": "Integração do banco vetorial Supabase com pgvector",
        "status": "A Fazer (To Do)",
        "assignee": "Não atribuído",
        "sprint": "Sprint 3 - Q3 2026",
        "priority": "Média"
    },
    "CORP-45": {
        "summary": "Atualização das diretrizes de segurança da informação",
        "status": "Concluído (Done)",
        "assignee": "Segurança / RH",
        "sprint": "Sprint 2 - Q3 2026",
        "priority": "Crítica"
    }
}


def _execute_jira_query(key: str, chave_ou_projeto: str) -> str:
    """Executa a lógica de busca real ou simulada do Jira."""
    # 1. Integração Real com Atlassian Jira Cloud REST API v3
    if settings.jira_url and settings.jira_api_token and settings.jira_user_email:
        try:
            import requests
            from requests.auth import HTTPBasicAuth
            
            # Sanitiza a URL base removendo rotas do frontend
            base_url = settings.jira_url.split("/jira")[0].rstrip("/")
            auth = HTTPBasicAuth(settings.jira_user_email.strip(), settings.jira_api_token.strip())
            headers = {"Accept": "application/json"}

            # Cenário A: Consulta direta por chave de issue (ex: LOR-416, CAR-10)
            if "-" in key:
                res = requests.get(f"{base_url}/rest/api/3/issue/{key}", headers=headers, auth=auth, timeout=8)
                if res.status_code == 200:
                    data = res.json()
                    fields = data.get("fields", {})
                    summary = fields.get("summary", "Sem título")
                    status = fields.get("status", {}).get("name", "Desconhecido")
                    assignee = fields.get("assignee", {}).get("displayName") if fields.get("assignee") else "Não atribuído"
                    priority = fields.get("priority", {}).get("name", "Normal")
                    issue_type = fields.get("issuetype", {}).get("name", "Tarefa")
                    
                    return (
                        f"📌 **Jira Issue {data.get('key')}**\n"
                        f"• **Título:** {summary}\n"
                        f"• **Status:** {status}\n"
                        f"• **Responsável:** {assignee}\n"
                        f"• **Tipo:** {issue_type}\n"
                        f"• **Prioridade:** {priority}\n"
                        f"• **Link:** {base_url}/browse/{data.get('key')}"
                    )

            # Cenário B: Busca por projeto (ex: LOR, CAR, DIG, BO, STAB)
            jql_query = f"project = '{key}' order by created DESC"
            res = requests.get(
                f"{base_url}/rest/api/3/search/jql",
                headers=headers,
                auth=auth,
                params={"jql": jql_query, "fields": "summary,status,assignee,priority", "maxResults": 5},
                timeout=8
            )
            if res.status_code == 200:
                issues = res.json().get("issues", [])
                if issues:
                    linhas = []
                    for i in issues:
                        f = i.get("fields", {})
                        k = i.get("key")
                        s = f.get("summary", "")
                        st = f.get("status", {}).get("name", "")
                        resp = f.get("assignee", {}).get("displayName", "Não atribuído") if f.get("assignee") else "Não atribuído"
                        linhas.append(f"• **[{k}]** {s}\n  └ Status: `{st}` | Responsável: {resp}")
                    
                    return f"📋 **Tarefas recentes no projeto Jira [{key}]:**\n\n" + "\n\n".join(linhas)

        except Exception:
            # Em caso de falha de rede temporária na API do Jira, prossegue para mock ou aviso
            pass

    # 2. Consulta ao repositório simulado (Mock Fallback)
    if key in MOCK_JIRA_ISSUES:
        issue = MOCK_JIRA_ISSUES[key]
        return (
            f"Issue: {key}\n"
            f"Título: {issue['summary']}\n"
            f"Status: {issue['status']}\n"
            f"Responsável: {issue['assignee']}\n"
            f"Sprint: {issue['sprint']}\n"
            f"Prioridade: {issue['priority']}"
        )
    
    # Busca por prefixo do projeto no mock
    matching = [
        f"{k}: {v['summary']} | Status: {v['status']}"
        for k, v in MOCK_JIRA_ISSUES.items()
        if k.startswith(key)
    ]
    if matching:
        return f"Tarefas encontradas no projeto {key}:\n" + "\n".join(matching)

    return f"Nenhuma tarefa encontrada com o identificador '{chave_ou_projeto}' no Jira."


@tool
def consultar_status_jira(chave_ou_projeto: str) -> str:
    """
    Útil para consultar o status de tarefas, issues, projetos ou sprints no Jira.
    Exemplos de entrada: 'LORENA-101', 'LORENA', 'CORP-45'.
    """
    t0 = time.time()
    key = chave_ou_projeto.upper().strip()
    try:
        result = _execute_jira_query(key, chave_ou_projeto)
        dur_ms = (time.time() - t0) * 1000
        metrics_collector.record_tool_call("consultar_status_jira", success=True, latency_ms=dur_ms)
        return result
    except Exception as e:
        dur_ms = (time.time() - t0) * 1000
        metrics_collector.record_tool_call("consultar_status_jira", success=False, latency_ms=dur_ms, error=str(e))
        raise
