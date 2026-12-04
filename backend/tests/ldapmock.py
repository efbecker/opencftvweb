"""AD simulado com ldap3 MOCK_SYNC para os testes."""
import ldap3

from app import ldapauth

BASE = "dc=armazemdc,dc=com,dc=br"
SVC = f"CN=svc_cftv,OU=Servicos,{BASE}"
G_NOC = f"CN=NOC-Analistas,OU=Grupos,{BASE}"
G_TI = f"CN=TI-Admins,OU=Grupos,{BASE}"
G_PARENT = f"CN=CFTV-Visualizadores,OU=Grupos,{BASE}"


def install(monkeypatch):
    server = ldap3.Server("fake-ad")
    seed = ldap3.Connection(server, client_strategy=ldap3.MOCK_SYNC)
    seed.strategy.add_entry(SVC, {"objectClass": ["user"], "sAMAccountName": "svc_cftv", "userPassword": "Svc#123"})
    seed.strategy.add_entry(f"CN=João Silva,OU=Usuarios,{BASE}", {
        "objectClass": ["user"], "sAMAccountName": "joao.silva", "displayName": "João Silva",
        "mail": "joao@armazem.cloud", "userPassword": "Joao#123", "memberOf": [G_NOC]})
    seed.strategy.add_entry(f"CN=Ana TI,OU=Usuarios,{BASE}", {
        "objectClass": ["user"], "sAMAccountName": "ana", "displayName": "Ana TI",
        "userPassword": "Ana#1234", "memberOf": [G_NOC, G_TI]})
    seed.strategy.add_entry(f"CN=Sem Grupo,OU=Usuarios,{BASE}", {
        "objectClass": ["user"], "sAMAccountName": "semgrupo", "userPassword": "Sem#1234", "memberOf": []})
    seed.strategy.add_entry(f"CN=Admin Local,OU=Usuarios,{BASE}", {
        "objectClass": ["user"], "sAMAccountName": "admin", "userPassword": "Outra#123", "memberOf": [G_TI]})
    calls = []

    def fake_connect(cfg, user, password):
        calls.append(user)
        if not cfg.servers or cfg.servers[0] == "down.example":
            raise ldapauth.LdapError("Nenhum servidor LDAP respondeu: down.example: timeout")
        c = ldap3.Connection(server, user=user, password=password, client_strategy=ldap3.MOCK_SYNC,
                             raise_exceptions=False)
        if not c.bind():
            raise ldapauth.LdapAuthFailed("invalidCredentials")
        return c, "ldaps://fake-ad:636"

    monkeypatch.setattr(ldapauth, "CONNECT", fake_connect)
    return calls


def config(**kw):
    d = dict(enabled=True, servers="ldaps://armazemad01.armazemdc.com.br", bind_dn=SVC, bind_password="Svc#123",
             user_base=BASE, user_filter="(&(objectClass=user)(sAMAccountName={username}))", group_base="",
             nested=False, default_role="deny",
             maps=[{"group_dn": G_NOC, "role": "operator"}, {"group_dn": G_TI.upper(), "role": "admin"}])
    d.update(kw)
    return d
