/* BIDGUARD 사람호출 PWA 서비스워커 — FCM 웹 푸시 수신 (앱이 닫혀 있거나 화면이 잠겨 있어도 브라우저가 알림 표시).
 * __FIREBASE_CONFIG__ 는 관제기가 공개 웹 설정(FCM_WEB_CONFIG_FILE)으로 바꿔 넣는다. 비밀값 없음.
 * 화면·사유 등 내용은 푸시에 없다. 알림을 누르면 인증된 앱에서 해당 호출을 연다. */
'use strict';
const CONFIG = __FIREBASE_CONFIG__;
importScripts('https://www.gstatic.com/firebasejs/10.14.1/firebase-app-compat.js');
importScripts('https://www.gstatic.com/firebasejs/10.14.1/firebase-messaging-compat.js');
if (CONFIG && CONFIG.apiKey) {
  firebase.initializeApp(CONFIG);
  firebase.messaging(); // webpush.notification 은 SDK 가 표시, fcm_options.link 로 열기
}
self.addEventListener('notificationclick', (event) => {
  // SDK 가 처리하지 못한 경우의 예비: 같은 범위(/hc/) 안의 호출 화면만 연다.
  const data = (event.notification && event.notification.data) || {};
  const ref = (data.FCM_MSG && data.FCM_MSG.data && data.FCM_MSG.data.ref) || data.ref || '';
  const url = '/hc/' + (ref ? '#call=' + encodeURIComponent(ref) : '');
  event.notification.close();
  event.waitUntil((async () => {
    const all = await clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const c of all) if (new URL(c.url).pathname.startsWith('/hc/')) { await c.focus(); c.navigate(url); return; }
    await clients.openWindow(url);
  })());
});
