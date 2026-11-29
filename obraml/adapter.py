"""ObraMétrica legacy project adapter. Never silently flatten polygon holes."""
def to_project(result,name='Proyecto experimental',city='Quito, Pichincha'):
    rooms=[];warnings=list(result.get('warnings',[]))
    for r in result['rooms']:
        if r['holes']:
            warnings.append('Ambiente omitido por contener huecos: '+r['name']);continue
        rooms.append({'id':r['id'],'name':r['name'],'points':r['points'],'layer':'AI-CANDIDATOS','source':r['source']+' · revisar', 'reviewed':False})
    return {'name':name,'city':city,'source':'experimental-ml','note':'Predicciones sin verificar; calibrar y revisar todos los ambientes.','sheets':[{'id':str(result['document']['page']),'name':result['document'].get('layout','Página '+str(result['document']['page']+1)),'kind':'image','image':result['image'],'bounds':[0,0,result['width'],result['height']],'rooms':rooms,'shapes':[],'unit':0,'scaleConfirmed':False,'warnings':warnings}]}
