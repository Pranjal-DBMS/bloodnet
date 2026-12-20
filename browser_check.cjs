const {spawn} = require('child_process')
const {keys, phase, today, tomorrow, port, profile} = JSON.parse(require('fs').readFileSync(0,'utf8'))
const origin = 'http://127.0.0.1:'+port
const chrome = spawn('C:/Program Files/Google/Chrome/Application/chrome.exe',[
  '--headless=new','--disable-background-networking','--no-first-run','--user-data-dir='+profile,
  '--remote-debugging-pipe','about:blank'
],{windowsHide:true,stdio:['ignore','ignore','ignore','pipe','pipe']})
let id=0, sid, buffer=''
const pending = new Map()
chrome.stdio[4].setEncoding('utf8').on('data',chunk=>{
  const messages=(buffer+chunk).split('\0')
  buffer=messages.pop()
  for(const line of messages){
    const msg=JSON.parse(line)
    if(msg.id){ pending.get(msg.id)(msg); pending.delete(msg.id) }
  }
})
function call(method,params={}){
  return new Promise((resolve,reject)=>{
    pending.set(++id,m=>m.error?reject(m.error):resolve(m.result))
    chrome.stdio[3].write(JSON.stringify({id,method,params,sessionId:sid})+'\0')
  })
}
async function js(expression){
  const res=await call('Runtime.evaluate',{expression,returnByValue:true})
  if(res.exceptionDetails) throw Error(res.exceptionDetails.exception.description)
  return res.result.value
}
const wait=ms=>new Promise(r=>setTimeout(r,ms))
async function ready(path){
  for(let i=0;i<35;i++){
    await wait(100)
    if(await js("document.readyState==='complete' && location.pathname==="+JSON.stringify(path))) return
  }
  throw Error(await js('document.body.innerText.slice(-1200)'))
}
async function open(role,path){
  await call('Network.setCookie',{name:'sessionid',value:keys[role],url:origin})
  await call('Page.navigate',{url:origin+path})
  await ready(path)
}
async function submit(role,key,action,data={},pk=1){
  console.log(role,key,action)
  const root='/records/'+key+'/'
  await open(role,root+(action==='new'?'new':pk)+'/')
  const selector=action==='new'?'.form-panel form':'form[data-record-action="'+action+'"]'
  await js('('+function(selector,data){
    window.confirm=()=>true
    const form=document.querySelector(selector)
    if(!form)throw Error(document.body.innerText.slice(-500))
    for(const [name,value] of Object.entries(data)){
      const input=form.elements.namedItem(name)
      if(!input)throw Error(name+' missing')
      if(input.type==='checkbox')input.checked=true
      else if(input.type==='file'){
        const dt=new DataTransfer()
        dt.items.add(new File(['%PDF-1.4 demo'],'demo.pdf',{type:'application/pdf'}))
        input.files=dt.files
      }else input.value=value
      input.dispatchEvent(new Event('input',{bubbles:true}))
      if(!input.value)throw Error('No option for '+name)
    }
    if(!form.checkValidity())throw Error([...form.querySelectorAll(':invalid')].map(x=>x.name))
    form.requestSubmit()
  }.toString()+')('+JSON.stringify(selector)+','+JSON.stringify(data)+')')
  await ready(root)
}
async function checkNearbyBanks() {
  const path = '/nearby-blood-banks/'
  await call('Browser.grantPermissions', {origin, permissions: ['geolocation']})
  await call('Emulation.setGeolocationOverride', {latitude: 26.8, longitude: 80.9, accuracy: 10})
  await open('donor', path)
  await js("document.getElementById('detect-nearby-location').click()")
  for (let i = 0; i < 40; i++) {
    if (await js("document.querySelector('[name=latitude]').value !== ''")) break
    await wait(100)
  }
  await js(`(() => {
    const form = document.getElementById('nearby-search-form')
    if (!form.elements.latitude.value) throw Error('Location was not populated')
    form.elements.blood_group.value = 'O+'
    form.elements.blood_component.value = 'RBC'
    form.elements.required_units.value = 10
    form.requestSubmit()
  })()`)
  for (let i = 0; i < 70; i++) {
    if (await js("document.querySelectorAll('.nearby-blood-info').length === 2")) break
    await wait(100)
  }
  const names = await js("Array.from(document.querySelectorAll('.nearby-bank-heading h3'), h => h.textContent.trim())")
  if (names.join('|') !== 'Bank2 Demo Blood Bank|Bank1 Demo Blood Bank') {
    throw Error('Unexpected nearby results: ' + names.join(', '))
  }
  await js("document.getElementById('id_radius').value='5';document.getElementById('nearby-search-form').requestSubmit()")
  for (let i = 0; i < 70; i++) {
    if (await js("document.querySelectorAll('.nearby-bank-card').length === 1")) break
    await wait(100)
  }
  if (!await js("document.querySelector('.nearby-result-heading').innerText.includes('within 5 km')")) {
    throw Error('Radius filter did not update')
  }
  await call('Emulation.setGeolocationOverride', {latitude: 26.9, longitude: 80.9, accuracy: 10})
  for (let i = 0; i < 70; i++) {
    if (await js("document.querySelector('.nearby-bank-heading h3')?.innerText.includes('Bank1')")) break
    await wait(100)
  }
  if (!await js("document.querySelector('.nearby-bank-heading h3')?.innerText.includes('Bank1')")) {
    throw Error('Live position change did not update the nearest bank')
  }
  console.log('Nearby search, radius and moving GPS passed')
}

async function checkAddress() {
  await call('Browser.grantPermissions', {origin, permissions: ['geolocation']})
  await call('Emulation.setGeolocationOverride', {latitude: 26.9, longitude: 80.9, accuracy: 10})
  await call('Page.navigate', {url: origin + '/register/Blood_Bank/'})
  await ready('/register/Blood_Bank/')
  await js("document.getElementById('id_city').value='Lucknow';document.getElementById('lookup-address').click()")
  for (let i = 0; i < 110; i++) {
    if (await js("!!document.querySelector('#address-options button')")) break
    await wait(100)
  }
  if (!await js("!!document.querySelector('#address-options button')")) {
    throw Error(await js("document.getElementById('address-feedback').innerText"))
  }
  await js("document.querySelector('#address-options button').click();document.getElementById('measure-distance').click()")
  await wait(1000)
  const result = await js("document.getElementById('destination-distance').innerText")
  if (!result.includes('km')) throw Error('Missing distance preview')
  console.log('Lucknow registration preview:', result)
}

async function run(){
  const t=await call('Target.createTarget',{url:'about:blank'})
  sid=(await call('Target.attachToTarget',{targetId:t.targetId,flatten:true})).sessionId
  await call('Network.enable')
  await call('Network.setBlockedURLs',{urls:['https://*']})
  await call('Emulation.setDeviceMetricsOverride',{width:390,height:850,deviceScaleFactor:1,mobile:true})
  if(phase===2){
    const yesterday=new Date(Date.parse(today)-86400000).toISOString().slice(0,10)
    await submit('bank1','donations','new',{donor:1,camp:1,donation_reference:'CAMP-001',donation_date:yesterday,blood_group:'O+',donated_units:1})
    return submit('bank1','donations','Verify',{},2)
  }
  if (process.env.TEST_LIVE_ADDRESS === '1') await checkAddress()
  await checkNearbyBanks()
  const need={blood_group:'O+',blood_component:'RBC',required_units:1,hospital_name:'Demo hospital'}
  await submit('donor','donations','new',{blood_bank:1,donation_reference:'QA-001',donation_date:today,blood_group:'O+',donated_units:1,receipt_file:true})
  await submit('bank1','donations','Verify')
  await submit('donor','redemptions','new',{...need,recipient_name:'Test recipient',blood_bank:1})
  await submit('bank1','redemptions','Issued',{checks:'Simulated checks and issuance for test only',physical_issuance_confirmed:true})
  await submit('donor','emergencies','new',{...need,patient_name:'Test patient',required_units:2,location:'Demo road',city:'Lucknow',urgency_level:'Critical',required_datetime:tomorrow+'T10:00'})
  await submit('bank2','emergencies','Decline')
  await submit('bank1','emergencies','Accepted')
  await submit('bank1','emergencies','Fulfilled',{fulfilment_remarks:'Test physical issuance recorded',physical_fulfilment_confirmed:true})
  await submit('bank1','exchanges','new',{required_blood_group:'O-',required_component:'RBC',required_units:2,receiving_bank:2,offered_blood_group:'A+',offered_component:'RBC',offered_units:2})
  await submit('bank2','exchanges','Approved')
  await submit('bank1','exchanges','In_Transit')
  for(const role of ['bank1','bank2'])await submit(role,'exchanges','Confirm',{physical_exchange_confirmed:true})
  await submit('admin','camps','new',{camp_name:'Demo camp',description:'Donation drive',address:'Demo road',city:'Lucknow',state:'UP',pincode:'226001',camp_date:tomorrow,start_time:'10:00',end_time:'16:00',collaboration_enabled:true})
  await submit('bank1','camps','Collaborate')
  await submit('volunteer','camps','Participate')
  await submit('admin','collaborations','Approve')
  await submit('admin','participations','Approve')
}
const timer=setTimeout(()=>{chrome.kill();process.exit(1)},70000)
run().catch(e=>{console.error(e);process.exitCode=1}).finally(async()=>{
  sid=undefined
  await call('Browser.close')
  clearTimeout(timer)
})
