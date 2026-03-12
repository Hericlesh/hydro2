import json
import asyncio
import os
import re
import traceback
import logging
import sys
from concurrent.futures import ThreadPoolExecutor

from openai import AzureOpenAI
from botbuilder.core import TurnContext
from botbuilder.integration.aiohttp import CloudAdapter, ConfigurationBotFrameworkAuthentication
from botbuilder.schema import Activity, DeliveryModes
from aiohttp import web
import aiohttp_cors
from azure.search.documents import SearchClient
from azure.core.credentials import AzureKeyCredential
from index_map import index_map
from datetime import datetime

logging.basicConfig(
    level=logging.DEBUG,
    format="[%(asctime)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)




# Configuração do Azure OpenAI
endpoint = os.getenv("ENDPOINT_URL", "https://jonat-m2ux729t-australiaeast.cognitiveservices.azure.com/")
subscription_key = os.getenv("AZURE_OPENAI_API_KEY", "EFJN3TGSGxi4YKdO9jdRiZ56Ot7OYAZLBiUiQMQEMrIhZ1fVxlY3JQQJ99AJACL93NaXJ3w3AAAAACOGSo6A")

# Configuração do Azure Search
search_endpoint = os.getenv("AZURE_SEARCH_ENDPOINT", "https://search-plat-prod-br-usina4-v01.search.windows.net")
search_api_key = os.getenv("AZURE_SEARCH_API_KEY", "HppPAezagC79UQTvvPE5IUnvoduUYO1WpNHoRI1juBAzSeBGIt8D")
# search_index_name = "adlsgen2-index"
search_index_name = "indexdinamico2"
search_client = SearchClient(endpoint=search_endpoint, index_name=search_index_name, credential=AzureKeyCredential(search_api_key))

# Inicializar o cliente OpenAI do Azure com autenticação baseada em chave
client = AzureOpenAI(
    azure_endpoint=endpoint,
    api_key=subscription_key,
    api_version="2024-05-01-preview",
)

_executor = ThreadPoolExecutor(max_workers=10)

# Configuração do Bot Framework com User-Assigned Managed Identity
class BotConfig:
    APP_TYPE = os.getenv("MicrosoftAppType", "UserAssignedMSI")
    APP_ID = os.getenv("MicrosoftAppId", "529411f3-df0d-4a41-baf6-b3f05857f280")
    APP_PASSWORD = os.getenv("MicrosoftAppPassword", "")
    APP_TENANTID = os.getenv("MicrosoftAppTenantId", "7bf3c791-82b6-4bcc-98b5-cb86a82f8c9b")

auth = ConfigurationBotFrameworkAuthentication(BotConfig)
adapter = CloudAdapter(auth)

# Handler de erros para o adapter
async def on_error(context: TurnContext, error: Exception):
    """Handler de erros global para o adapter."""
    log_debug(f"[on_error] Erro capturado: {error}")
    log_debug(traceback.format_exc())

    try:
        await context.send_activity(
            Activity(
                type="message",
                text="Desculpe, ocorreu um erro interno. Por favor, tente novamente."
            )
        )
    except Exception as send_err:
        log_debug(f"[on_error] Falha ao enviar mensagem de erro ao usuário: {send_err}")

    try:
        user_id = context.activity.from_property.id
        if user_id and user_id in bot_instance_context:
            del bot_instance_context[user_id]
            log_debug(f"[on_error] Contexto do usuário {user_id} limpo após erro.")
    except Exception:
        pass

bot_instance_context = {}

adapter.on_turn_error = on_error

# Dicionário de palavras-chave para identificar o assistente
keywords = {
    'atualizacao': ['bases', 'bases de dados', 'atualização', 'informação atual', 'atualizadas', 'atualizações', 'atualizados', 'dados'],
    'telemetria': ['telemetria', 'preciptação', 'preciptacao', 'reservatório', 'vazão', 'telemétricos', 'telemetricos'],
    'healthindex': ['saúde', 'healthindex', 'indice de saúde', 'saude', 'indice de frequencia', 'índice de frequencia', 'índice de frequência', 'indice de frequência'],
    'equipamentos': ['equipamentos', 'tag', 'Subtag', 'Tag', 'TAG', 'subtag', 'Equipamentos', 'equipamento', 'Família', 'família', 'familia', 'titulo', 'título', 'Título'],
    'seguranca': ['condição', 'condicao', 'condiçao', 'seguranca', 'segurança'],
    'situacao': ['situacao', 'status', 'situação', 'situaçao'],
    'inspecao': ['inspeção', 'inspecoes', 'inspeções', 'verificacoes', 'verificações', 'verificação','inspecao','vistoria', 'responsável', 'responsavel', 'inspetor'],
    'previsaotempo': ['previsão', 'tempo', 'meteorologia', 'chuva', 'chuvas'],
    'alertas': ['alertas', 'aviso', 'alerta', 'atualização critica', 'atualização crítica', 'crítica', 'critica'],
    'instrumentos': ['instrumentos', 'instrumento', 'instrumentação'],
    'geral': ['Bom Dia','bom dia','ola', 'oi', 'boa tarde', 'boa noite', 'tudo bem','dia']
}



def load_instructions(assistant_name):
    filename = os.path.join(os.path.dirname(__file__), f"{assistant_name}.txt")
    try:
        with open(filename, "r", encoding="utf-8") as file:
            instructions = file.read()
    except FileNotFoundError:
        log_debug(f"Instruções para o assistente '{assistant_name}' não encontradas.")
        return ""
    data_hoje = datetime.now().strftime("%d/%m/%Y")
    instructions = instructions.replace("{{data_de_hoje}}", data_hoje)

    return instructions


def log_debug(message: str):
    try:
        logger.info(message)
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(os.path.join(os.path.dirname(__file__), "bot_debug.log"), "a", encoding="utf-8") as log_file:
            log_file.write(f"[{timestamp}] {message}\n")
    except Exception:
        pass


# (mantido urlparse apenas por compatibilidade; funções de override de serviceUrl foram removidas)

# Garante que o arquivo de log exista (para `Get-Content -Wait`)
try:
    open(os.path.join(os.path.dirname(__file__), "bot_debug.log"), "a", encoding="utf-8").close()
except Exception:
    pass

class AzureOpenAIBot:
    def __init__(self):
        self.user_context = {}
        global bot_instance_context
        bot_instance_context = self.user_context

    async def _run_sync(self, func, *args, **kwargs):
        """Executa funções síncronas (OpenAI/Search) em thread separada para não bloquear o event loop."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(_executor, lambda: func(*args, **kwargs))

    async def delete_previous_assistant(self, assistant_id):
        """Função para deletar o assistente antigo ao trocar de contexto."""
        try:
            await self._run_sync(client.beta.assistants.delete, assistant_id=assistant_id)
            log_debug(f"Assistente {assistant_id} deletado com sucesso.")
        except Exception as e:
            log_debug(f"Erro ao deletar o assistente: {e}")

    async def on_turn(self, turn_context: TurnContext):
        user_id = None
        try:
            if turn_context.activity.type == "conversationUpdate":
                if turn_context.activity.members_added:
                    for member in turn_context.activity.members_added:
                        if member.id != turn_context.activity.recipient.id:
                            await turn_context.send_activity(
                                Activity(type="message", text="Olá! Sou o assistente virtual. Como posso ajudar?")
                            )
                return

            if turn_context.activity.type != "message":
                return

            log_debug(
                f"on_turn | channelId={turn_context.activity.channel_id} | "
                f"serviceUrl={turn_context.activity.service_url} | "
                f"deliveryMode={getattr(turn_context.activity, 'delivery_mode', None)}"
            )
            user_message = turn_context.activity.text
            if not user_message or not user_message.strip():
                return
            user_id = turn_context.activity.from_property.id
            log_debug(f"Mensagem do usuário: {user_message}")

            assistant_key = self.get_assistant_id(user_message)

            if assistant_key is None:
                if user_id in self.user_context:
                    assistant_key = self.user_context[user_id]["assistant_key"]
                else:
                    assistant_key = "geral"

            instructions = load_instructions(assistant_key)

            if user_id in self.user_context and self.user_context[user_id]["assistant_key"] != assistant_key:
                previous_assistant_id = self.user_context[user_id]["assistant_id"]
                await self.delete_previous_assistant(previous_assistant_id)

            if user_id not in self.user_context or self.user_context[user_id]["assistant_key"] != assistant_key:
                assistant = await self._run_sync(
                    client.beta.assistants.create,
                    model="gpt-35-turbo",
                    instructions=instructions,
                    temperature=0.3,
                    top_p=1
                )
                assistant_id = assistant.id
                log_debug(f"Assistente -- :{assistant_id} ")

                thread = await self._run_sync(client.beta.threads.create)
                thread_id = thread.id

                self.user_context[user_id] = {
                    "assistant_key": assistant_key,
                    "assistant_id": assistant_id,
                    "thread_id": thread_id
                }

                log_debug(f"Nova thread criada para o usuário {user_id} com o assistente {assistant_key}.")
            else:
                thread_id = self.user_context[user_id]["thread_id"]
                assistant_id = self.user_context[user_id]["assistant_id"]
                log_debug(f"Reutilizando a thread existente para o usuário {user_id} com o assistente {assistant_key}.")

            search_terms = self.extract_search_terms(user_message, user_id)
            search_results = await self.search_data(search_terms, assistant_id=assistant_key)

            formatted_data = self.format_search_results(search_results, assistant_id=assistant_key)

            user_message += f"\n\nDados relevantes para atualização:\n{formatted_data}"

            await self._run_sync(
                client.beta.threads.messages.create,
                thread_id=thread_id,
                role="user",
                content=user_message
            )

            run = await self._run_sync(
                client.beta.threads.runs.create,
                thread_id=thread_id,
                assistant_id=assistant_id
            )

            while run.status in ['queued', 'in_progress', 'cancelling']:
                await asyncio.sleep(1)
                run = await self._run_sync(
                    client.beta.threads.runs.retrieve,
                    thread_id=thread_id,
                    run_id=run.id
                )

            response = await self._get_response_from_run(run, thread_id)
            log_debug(f"Resposta do assistente: {response}")
            await turn_context.send_activity(Activity(type="message", text=response))

        except Exception as e:
            log_debug(f"Erro no on_turn: {e}")
            log_debug(traceback.format_exc())

            if user_id and user_id in self.user_context:
                del self.user_context[user_id]
                log_debug(f"Contexto do usuário {user_id} limpo após erro no on_turn.")

            try:
                await turn_context.send_activity(
                    Activity(type="message", text="Erro interno ao processar a mensagem. Tente novamente.")
                )
            except Exception as send_err:
                log_debug(f"Falha ao enviar mensagem de erro ao usuário: {send_err}")

    def get_assistant_id(self, user_message: str) -> str:
        for key, phrases in keywords.items():
            for phrase in phrases:
                if phrase.lower() in user_message.lower():
                    return key
        return None
    
    def extract_search_terms(self, user_message,user_id):
        """Extrai termos de busca relevantes da mensagem do usuário para o Azure Search."""
        stop_words = ["está", "com", "qual", "de", "o", "a", "os", "as", "em"]
        words = [word for word in user_message.lower().split() if word not in stop_words]
        normalized_message = ' '.join(user_message.lower().split())
        comparison_list = [ 
            "lucia cherubim",
            "esmeril",
            "arvoredo",
            "lençóis",
            "salto góes",
            "paiol",
            "barra da paciência",
            "são sebastião",
            "rio do peixe",
            "pirapó",
            "andorinhas",
            "três saltos",
            "lavrinha",
            "socorro",
            "guaporé",
            "monjolinho",
            "pinheirinho",
            "santa alice",
            "saltinho",
            "barra grande",
            "alto irani",
            "são josé",
            "são joaquim",
            "novo horizonte",
            "são gonçalo",
            "eloy chaves",
            "gavião peixoto",
            "salto grande",
            "turvinho",
            "serra da mesa",
            "diamante",
            "plano alto",
            "santa luzia",
            "capão preto",
            "americana",
            "pinhal",
            "foz do chapecó",
            "chibarro",
            "castro alves",
            "dourados",
            "buritis",
            "santana",
            "jaguari",
            "figueirópolis",
            "campos novos",
            "ninho da águia",
            "ludesa",
            "14 de julho",
            "monte claro",
            "varginha",
            "boa vista 2",
            "cocais grande",
            "corrente grande",
            "mata velha",
            "varzea alegre"
        ]
        matched_word = None
        usina_name=None

        for phrase  in comparison_list:
            if phrase  in normalized_message:
                matched_word = phrase
                break 

   
        if matched_word:
            self.user_context[user_id]["last_usina"] = matched_word
        elif user_id in self.user_context and "last_usina" in self.user_context[user_id]:
            matched_word = self.user_context[user_id]["last_usina"]

        usina_name = matched_word
        indice_type = None
        tag = None
        modelo = None  

        

        if "usina" in words:
            usina_index = words.index("usina")
            if usina_index + 1 < len(words):
                usina_name = "usina " + words[usina_index + 1]
                # Armazena a usina mencionada no contexto do usuário
                self.user_context[user_id]["last_usina"] = usina_name

                 # Caso não seja mencionada, usa a última usina do contexto
        if not usina_name and user_id in self.user_context:
            usina_name = self.user_context[user_id].get("last_usina")

        if "crítica" in words or "critica" in words:
            indice_type = "situação crítica OR emergência"

        # Usa expressão regular para detectar e extrair tag com base em padrões como "tag INA-05" ou "TAG PZAF-07"
        match = re.search(r'\btag\s*([a-zA-Z0-9-]+)', user_message, re.IGNORECASE)
        if match:
            tag = match.group(1).strip()  # Extrai o valor da tag após "tag" ou "TAG"

        # Identifica o modelo se ele estiver na mensagem
        modelos_validos = ["GEM15", "GFS05", "ICON", "MFGLOBAL", "NEMSGLOBAL", "NEMSSA", "SA01", "UMGLOBAL10", "NEMSGLOBAL_E"]
        for modelo_nome in modelos_validos:
            if modelo_nome.lower() in user_message.lower():
                modelo = modelo_nome
                break

        return {"usina": usina_name, "indice": indice_type, "tag": tag, "modelo": modelo,"matched_word": matched_word}



    async def search_data(self, search_terms, assistant_id=None):
        """Consulta o Azure Search usando termos de busca extraídos dinamicamente."""
        try:
            if assistant_id == "geral":
                return []

            search_text = " ".join(filter(None, [search_terms['usina'], search_terms['indice'],search_terms['tag']])).strip()
            search_text2 = " ".join(filter(None, [search_terms['matched_word']])).strip()
            tag = search_terms.get("tag", None)
            modelo = search_terms.get("modelo", None)
            usina = search_terms.get("usina", None)
            order_by = None
            filter_expression = None

            if assistant_id == "atualizacao":
                filter_expression = "metadata_storage_name eq 'atualizacao.json'"
            elif assistant_id == "equipamentos":
                if tag:
                    filter_expression = f"metadata_storage_name eq 'equipamentos.json' and Tag_do_Equipamento_do_SGSB eq '{tag}'"
                else:
                    filter_expression = "metadata_storage_name eq 'equipamentos.json'"
            elif assistant_id == "alertas":
                filter_expression = "metadata_storage_name eq 'alertas.json'"
                order_by = "Data_de_Leitura_do_Alerta desc"
            elif assistant_id == "telemetria":
                filter_expression = "metadata_storage_name eq 'telemetria.json'"
            elif assistant_id == "instrumentos":
                filter_expression = "metadata_storage_name eq 'equipamentos.json'"
            elif assistant_id == "inspecao":
                filter_expression = "metadata_storage_name eq 'inspecao.json'"
            elif assistant_id == "healthindex":
                filter_expression = "metadata_storage_name eq 'healthindex.json'"
            elif assistant_id == "seguranca":
                filter_expression = "metadata_storage_name eq 'seguranca.json'"
            elif assistant_id == "situacao":
                filter_expression = "metadata_storage_name eq 'situacao.json'"
            elif assistant_id == "previsaotempo":
                filter_expression = "metadata_storage_name eq 'previsaotempo.json'"
                if search_text:
                    filter_expression += f" and search.ismatch('{search_text2}')"
                if modelo:
                    filter_expression += f" and Modelo_de_Previsao eq '{modelo}'"
                order_by = "Data_de_Previsao desc"
            else:
                log_debug(f"Assistente '{assistant_id}' não possui filtro de busca configurado.")
                return []

            if assistant_id not in index_map:
                log_debug(f"Assistente '{assistant_id}' não possui mapeamento em index_map.")
                return []

            search_results = await self._run_sync(
                search_client.search,
                search_text,
                filter=filter_expression,
                select=index_map[assistant_id],
                order_by=order_by,
                top=800
            )

            # Exibe os resultados retornados
            search_results_list = [doc for doc in search_results]
            
            for doc in search_results_list:
                data_alerta = doc.get("Data_de_Leitura_do_Alerta")
                if data_alerta:
                    try:
                        doc["Data_de_Leitura_do_Alerta"] = datetime.strptime(str(data_alerta)[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
                    except Exception:
                        pass  # Keep the original value if parsing fails

            return search_results_list
        except Exception as e:
            log_debug(f"Erro ao realizar a pesquisa: {e}")
            return []




    def format_search_results(self, search_results, assistant_id=None):
        """Formata os resultados do Azure Search para adicionar ao contexto do usuário."""
        if assistant_id == "atualizacao":
            # Extrai e formata apenas os campos 'nome_arquivo' e 'dt_ingest' para o assistente de atualização
            formatted_data = "\n".join(
                f"- Descrição do Assunto: {result.get('Descricao_do_Assunto_na_Base_de_Dados', 'Descrição não disponível')}\n"
                f"- Data: {result.get('Data_de_Atualizacao_na_Base_de_Dados', 'Data não disponível')}\n"
                for result in search_results
            )
        elif assistant_id == "alertas":
            # Extrai e formata os dados específicos para o assistente de alerta
            formatted_data = "\n".join(
                f"- Usina: {result.get('Nome_da_Usina_do_Alerta', 'Usina não disponível')}\n"
                f"- Descrição: {result.get('Descricao_do_Alerta', 'Descrição não disponível')}\n"
                f"- Data da Leitura: {result.get('Data_de_Leitura_do_Alerta', 'Data não disponível')}\n"
                f"- Data de Ingestão: {result.get('dt_ingest', 'Data de ingestão não disponível')}"
                for result in search_results
            )
        elif assistant_id == "equipamentos":
            formatted_data = "\n".join(
                f"  - Data de Leitura do equipamento: {result.get('Data_de_Leitura_do_Equipamento_do_SGSB', 'Data não disponível')}\n"
                f"  - Nome da Usina: {result.get('Nome_da_Usina_do_Equipamento_do_SGSB', 'Nome não disponível')}\n"
                f"  - Nome do Equipamento: {result.get('Nome_do_Equipamento_do_SGSB', 'Nome não disponível')}\n"
                f"  - Tag: {result.get('Tag_do_Equipamento_do_SGSB', 'Tag não disponível')}\n"
                f"  - Descrição da Tag: {result.get('Descricao_da_Tag_do_Equipamento_do_SGSB', 'Descrição não disponível')}\n"
                f"  - Descrição da Subtag: {result.get('Descricao_da_Subtag_do_Equipamento_do_SGSB', 'Descrição não disponível')}\n"
                f"  - Estrutura: {result.get('Descricao_da_Estrutura_do_Equipamento_do_SGSB', 'Estrutura não disponível')}\n"
                f"  - Unidade de Medida: {result.get('Unidade_de_Medida_do_Equipamento_do_SGSB', 'Unidade não disponível')}\n"
                f"  - Família: {result.get('Descricao_da_Familia_do_Equipamento_do_SGSB', 'Família não disponível')}\n"
                f"  - Título: {result.get('Descricao_do_Titulo_do_Equipamento_do_SGSB', 'Título não disponível')}\n"
                f"  - Valor do Resultado: {result.get('Valor_do_Resultado_do_Equipamento_do_SGSB', 'Valor não disponível')}\n"
                f"  - Data de Ingestão: {result.get('dt_ingest', 'Data de ingestão não disponível')}"
                for result in search_results
            )
        elif assistant_id == "telemetria":
            formatted_data = "\n".join(
                f"  - Nome da Usina: {result.get('Nome_da_Usina_da_Telemetria', 'Nome não disponível')}\n"
                f"  - Nome da Estação: {result.get('Nome_da_Estacao_da_Telemetria', 'Nome não disponível')}\n"
                f"  - Data de Leitura da Telemetria: {result.get('Data_da_Leitura_da_Telemetria', 'Data não disponível')}\n"
                f"  - Valor da Chuva: {result.get('Valor_da_Chuva_da_Telemetria_mm', 'Valor não disponível')}\n"
                f"  - Valor do Nivel: {result.get('Valor_do_Nivel_da_Telemetria_m', 'Valor não disponível')}\n"
                f"  - Valor da Vazão: {result.get('Valor_da_Vazao_da_Telemetria_m3s', 'Valor não disponível')}\n"
                f"  - Data de Ingestão: {result.get('dt_ingest', 'Data de ingestão não disponível')}\n"
                for result in search_results
            )
        elif assistant_id == "previsaotempo":
            formatted_data = "\n".join(
                f"  - Modelo Previsão: {result.get('Modelo_de_Previsao', 'Modelo não disponível')}\n"
                f"  - Nome Usina: {result.get('Nome_da_Usina_de_Previsao', 'Nome não disponível')}\n"
                f"  - Data Previsão: {result.get('Data_de_Previsao', 'Data não disponível')}\n"
                f"  - Valor Previsão de Chuva: {result.get('Valor_de_Previsao_de_Chuva', 'Valor não disponível')}\n"
                f"  - Data de Ingestão: {result.get('dt_ingest', 'Data de ingestão não disponível')}\n"
                for result in search_results
            )
        elif assistant_id == "instrumentos":
            formatted_data = "\n".join(
                f"  - Nome da Usina: {result.get('Nome_da_Usina_do_Instrumento_do_Fractal', 'Nome não disponível')}\n"
                f"  - Data de Leitura do Instrumento: {result.get('Data_de_Leitura_do_Instrumento_do_Fractal', 'Data não disponível')}\n"
                f"  - Nome do Instrumento: {result.get('Nome_do_Instrumento_do_Fractal', 'Valor não disponível')}\n"
                f"  - Valor do Instrumento: {result.get('Valor_do_Resultado_do_Instrumento_do_Fractal', 'Valor não disponível')}\n"
                f"  - Data de Ingestão: {result.get('dt_ingest', 'Data não disponível')}\n"
                for result in search_results
            )
        elif assistant_id == "situacao":
            formatted_data = "\n".join(
                f"  - Nome da Usina: {result.get('Nome_da_Usina_do_Status_de_Situacao', 'Nome não disponível')}\n"
                f"  - Descrição do Status: {result.get('Descricao_do_Status_de_Situacao', 'Data não disponível')}\n"
                f"  - Data de Ingestão: {result.get('dt_ingest', 'Data não disponível')}\n"
                for result in search_results
            )
        elif assistant_id == "inspecao":
            formatted_data = "\n".join(
                f"  - Nome da Usina: {result.get('Nome_da_Usina_Inspecionada', 'Nome não disponível')}\n"
                f"  - Data Planejada de Inspeção: {result.get('Data_Planejada_de_Inspecao', 'Data não disponível')}\n"
                f"  - Data Reazliada de Inspeção: {result.get('Data_Realizada_de_Inspecao', 'Valor não disponível')}\n"
                f"  - Nome do Responsavel pela Inspeção: {result.get('Nome_do_Responsavel_pela_Inspecao', 'Responsavel não disponível')}\n"
                f"  - Data de Ingestão: {result.get('dt_ingest', 'Data não disponível')}\n"
                for result in search_results
            )
        elif assistant_id == "seguranca":
            formatted_data = "\n".join(
                f"  - Nome Usina: {result.get('Nome_da_Usina_de_Condicao_de_Seguranca', 'Nome não disponível')}\n"
                f"  - Descrição da Condição: {result.get('Descricao_da_Condicao_de_Seguranca', 'Descrição não disponível')}\n"
                f"  - Data Ingest: {result.get('dt_ingest', 'Data Não disponível')}\n"
                for result in search_results
            )
        elif assistant_id == "healthindex":
            formatted_data = "\n".join(
                f"- Nome Usina: {result.get('Nome_da_Usina_do_Indice_de_Saude', 'Nome não disponível')}\n"
                f"- Índice de Saúde dos Alertas: {result.get('Valor_do_Indice_de_Saude_dos_Alertas', 'Dado não disponível')}\n"
                f"- Índice de Saúde da Telemetria: {result.get('Valor_do_Indice_de_Saude_da_Telemetria', 'Dado não disponível')}\n"
                f"- Índice de Saúde da Inspeção: {result.get('Valor_do_Indice_de_Saude_da_Inspecao', 'Dado não disponível')}\n"
                f"- Índice de Saúde da Frequência de Medição: {result.get('Valor_do_Indice_de_Saude_da_Frequencia_de_Medicao', 'Dado não disponível')}\n"
                f"- Índice de Saúde das Sirenes: {result.get('Valor_do_Indice_de_Saude_das_Sirenes', 'Dado não disponível')}\n"
                f"- Índice de Saúde da Usina: {result.get('Valor_do_Indice_de_Saude_da_Usina', 'Dado não disponível')}\n"
                f"- Data Ingest: {result.get('dt_ingest', 'Data Não disponível')}"
                for result in search_results
            )
        else:
            formatted_data = ""
               
        return formatted_data

    async def _get_response_from_run(self, run, thread_id):
        if run.status == 'completed':
            messages_response = await self._run_sync(client.beta.threads.messages.list, thread_id=thread_id)
            messages = list(messages_response)

            if messages:
                last_message = messages[0]
                if last_message.content:
                    for content_block in last_message.content:
                        if hasattr(content_block, 'text') and hasattr(content_block.text, 'value'):
                            return re.sub(r"【.*?】", "", content_block.text.value)
            return "Nenhum conteúdo encontrado na mensagem."
        elif run.status == 'requires_action':
            return "A execução requer ação adicional."
        elif run.status == 'failed':
            return "Desculpe, ocorreu um erro ao processar. Tente novamente em instantes."
        else:
            return f"Status da execução: {run.status}"

bot = AzureOpenAIBot()


async def messages(req):
    log_debug(">>> Requisição recebida em /api/messages")
    try:
        body = await req.json()
        log_debug(f"Body JSON recebido: {json.dumps(body, default=str)[:500]}")

        log_debug(
            "INCOMING RAW | "
            f"remote={getattr(req, 'remote', None)} | "
            f"user-agent={req.headers.get('User-Agent')} | "
            f"auth={'present' if req.headers.get('Authorization') else 'empty'} | "
            f"raw.channelId={body.get('channelId')} | "
            f"raw.serviceUrl={body.get('serviceUrl')} | "
            f"raw.type={body.get('type')}"
        )

        activity = Activity().deserialize(body)
        log_debug(
            f"CHEGOU /api/messages | channelId={activity.channel_id} | "
            f"serviceUrl={activity.service_url} | type={activity.type} | "
            f"deliveryMode(before)={getattr(activity, 'delivery_mode', None)}"
        )
        auth_header = req.headers.get("Authorization", "")

        is_emulator = activity.channel_id == "emulator"
        if activity.service_url and "localhost" in activity.service_url.lower():
            is_emulator = True

        log_debug(f"is_emulator={is_emulator}")

        if is_emulator:
            log_debug("Processando no modo EMULATOR (callback via serviceUrl)")
            try:
                await adapter.process_activity(auth_header, activity, bot.on_turn)
                log_debug("Processamento EMULATOR concluído com sucesso")
            except Exception as proc_error:
                log_debug(f"Erro no process_activity (emulator): {proc_error}")
                log_debug(traceback.format_exc())
            return web.Response(status=200)

        if activity.channel_id == "webchat":
            activity.delivery_mode = DeliveryModes.expect_replies
            log_debug(f"deliveryMode(after)={activity.delivery_mode}")

        try:
            invoke_response = await adapter.process_activity(auth_header, activity, bot.on_turn)
        except Exception as proc_error:
            log_debug(f"Erro no process_activity: {proc_error}")
            log_debug(traceback.format_exc())
            return web.Response(status=200)

        if invoke_response is None:
            return web.Response(status=200)

        return web.json_response(invoke_response.body, status=invoke_response.status)
    except json.JSONDecodeError as je:
        log_debug(f"Erro JSON decode: {je}")
        return web.Response(status=400, text="Invalid JSON")
    except Exception as e:
        log_debug(f"Erro ao processar a mensagem: {e}")
        log_debug(traceback.format_exc())
        return web.Response(status=200)

async def health(request):
    return web.json_response({"status": "ok"})

async def root(request):
    """Página inicial para verificar se o bot está rodando."""
    return web.Response(text="Bot Azure OpenAI - OK", content_type="text/plain")

app = web.Application()
cors = aiohttp_cors.setup(app, defaults={
    "*": aiohttp_cors.ResourceOptions(
        allow_credentials=True,
        expose_headers="*",
        allow_headers="*",
        allow_methods=["GET", "POST", "OPTIONS"]
    )
})

root_route = app.router.add_get("/", root)
cors.add(root_route)


route = app.router.add_post("/api/messages", messages)
cors.add(route)


health_route = app.router.add_get("/health", health)
cors.add(health_route)

if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    log_debug(f"BOT STARTED on 0.0.0.0:{port}")
    web.run_app(app, host="0.0.0.0", port=port)