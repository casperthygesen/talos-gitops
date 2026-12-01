module.exports = {
  hostRules: [
    {
      "hostType": 'docker',
      "matchHost": 'ghcr.io',
      "username": 'casperthygesen',
      "password": process.env.RENOVATE_PAT_TOKEN,
    }
  ]
}
