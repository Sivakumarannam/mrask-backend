// Declarative CI/CD pipeline for the Django API.
//
// Needs on the Jenkins side:
//   * Plugins: Pipeline, Docker Pipeline, Credentials Binding, SSH Agent
//   * Credentials:  "dockerhub"          (username + password / access token)
//                   "deploy-ssh-key"     (SSH private key of the deploy user on the server)
//                   "ansible-inventory"  (secret file: a copy of ansible/inventory.ini.example with the real server IP)
//                   "ansible-secrets"    (secret file, YAML: vault_django_secret_key and vault_db_password)
//   * The agent that runs the Deploy stage needs docker CLI + ansible installed.
//
// Flow: test -> build image -> push (main only) -> manual approval -> deploy with Ansible (main only).

pipeline {
  agent any

  options {
    timestamps()
    disableConcurrentBuilds()
    buildDiscarder(logRotator(numToKeepStr: '20'))
    timeout(time: 30, unit: 'MINUTES')
  }

  parameters {
    string(name: 'DOCKERHUB_USER', defaultValue: 'sivakumarannam', description: 'Docker Hub account that owns the image')
  }

  environment {
    IMAGE = "${params.DOCKERHUB_USER}/mrask-backend"
  }

  stages {
    stage('Checkout') {
      steps {
        checkout scm
        script {
          env.TAG = "${env.BUILD_NUMBER}-${sh(script: 'git rev-parse --short HEAD', returnStdout: true).trim()}"
        }
      }
    }

    stage('Test') {
      agent { docker { image 'python:3.11-slim' } }
      steps {
        sh '''
          python -m venv .venv
          . .venv/bin/activate
          pip install --quiet -r requirements.txt
          python manage.py test
        '''
      }
    }

    stage('Build image') {
      steps {
        sh 'docker build -t "$IMAGE:$TAG" -t "$IMAGE:latest" .'
      }
    }

    stage('Push image') {
      when { branch 'main' }
      steps {
        withCredentials([usernamePassword(credentialsId: 'dockerhub', usernameVariable: 'DH_USER', passwordVariable: 'DH_PASS')]) {
          // Single quotes: the secret is read from the environment by the shell, never interpolated by Groovy.
          sh 'echo "$DH_PASS" | docker login -u "$DH_USER" --password-stdin'
          sh 'docker push "$IMAGE:$TAG" && docker push "$IMAGE:latest"'
        }
      }
    }

    stage('Approve deploy') {
      when { branch 'main' }
      steps {
        input message: "Deploy ${env.IMAGE}:${env.TAG} to production?", ok: 'Deploy'
      }
    }

    stage('Deploy') {
      when { branch 'main' }
      steps {
        sshagent(credentials: ['deploy-ssh-key']) {
          withCredentials([
            file(credentialsId: 'ansible-inventory', variable: 'INVENTORY'),
            file(credentialsId: 'ansible-secrets', variable: 'SECRETS')
          ]) {
            sh '''
              ansible-galaxy collection install -r ansible/requirements.yml
              ansible-playbook -i "$INVENTORY" ansible/deploy.yml \
                -e "@$SECRETS" -e image_name="$IMAGE" -e image_tag="$TAG"
            '''
          }
        }
      }
    }
  }

  post {
    always {
      sh 'docker logout || true'
    }
    success { echo "Pipeline finished: ${env.IMAGE}:${env.TAG}" }
    failure { echo 'Pipeline failed - check the stage logs above.' }
  }
}
