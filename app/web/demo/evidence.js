'use strict';
if (['/assets/demo/index.html', '/assets/experience/index.html'].includes(location.pathname)) {
  location.replace('/demo/domestic-expense?lang=' + (new URL(location.href).searchParams.get('lang') === 'en' ? 'en' : 'ja'));
}
