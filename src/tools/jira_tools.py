"""Ferramenta para consulta de status de projetos e tarefas no Jira.

Conceito-Chave para a Certificação Oracle:
- Tool Use / Function Calling: O LLM não executa a API diretamente por questões de segurança.
  Em vez disso, ele infere os argumentos e emite um schema de chamada (JSON).
  O runtime (nossa aplicação) intercepta, executa o método com segurança e devolve
  o resultado como 'Observation' para o modelo sintetizar a resposta final.
"""

from typing import Optional
from langchain_core.tools import tool
from src.config import settings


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


@tool
def consultar_status_jira(chave_ou_projeto: str) -> str:
    """
    Útil para consultar o status de tarefas, issues, projetos ou sprints no Jira.
    Exemplos de entrada: 'LORENA-101', 'LORENA', 'CORP-45'.
    """
    key = chave_ou_projeto.upper().strip()

    # Se credenciais reais existirem no futuro, a chamada REST é feita aqui.
    if settings.jira_url and settings.jira_api_token:
        # Placeholder para chamada real via atlassian-python-api ou requests
        pass

    # Consulta ao repositório mock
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
    
    # Busca por prefixo do projeto
    matching = [
        f"{k}: {v['summary']} | Status: {v['status']}"
        for k, v in MOCK_JIRA_ISSUES.items()
        if k.startswith(key)
    ]
    if matching:
        return f"Tarefas encontradas no projeto {key}:\n" + "\n".join(matching)

    return f"Nenhuma tarefa encontrada com o identificador '{chave_ou_projeto}' no Jira."
